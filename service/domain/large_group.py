"""Large-group route review (大团路线复核).

The updated population rule bands parties by headcount: ``small`` covers
parties of at most eight (八人以下) and ``twelve`` is the dedicated twelve
-person band (十二人分档). The old pooled ranking mixed the eight small
basket-weaving successes with the two twelve-person basket early exits; that
ranking is void for large-group routing.

The review re-checks the morning observations through their *original*
receipt/event numbers (it never records new samples), recomputes
tier-isolated evidence for the standing queue stop and the alternative route,
and issues exactly one immutable continuation. The persisted receipt also
carries the quantified loss attached to the route that was not chosen.

Retry of the same review identifier replays the stored receipt; concurrent
submissions create a single review row. The observation summary is a bounded
set-based query so 200 records return well under a second.
"""
import json
import re
import sqlite3

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import editions, events, live_sources, strategy
from .editions import identifier, integer

REVIEW_TABLE = 'large_group_route_review'

KEEP_ORIGINAL = 'keep_original'
SWITCH_ALTERNATIVE = 'switch_alternative'
DECISIONS = (KEEP_ORIGINAL, SWITCH_ALTERNATIVE)

# Smoothing mirrors strategy.select's Beta(2, 2) prior.
PRIOR_GOOD = 2
PRIOR_BAD = 2
DEFAULT_LIMIT = 200
MAX_LIMIT = 5000
MAX_REFS = 2000

REVIEW_ID_NAMES = ('review_id', 'run', 'review_run', 'review', 'check_id', 'route_review_id',
                  'advice_id', 'receipt', 'id')
SCOPE_NAMES = ('scope', 'street', 'surface')
AT_NAMES = ('at', 'decision_at', 'reviewed_at', 'checked_at')
PARTY_NAMES = ('party_size', 'group_size', 'party_count', 'visitors', 'size', 'headcount')
TIER_NAMES = ('party_tier', 'group_tier', 'tier', 'band', 'size_tier')
ORIGINAL_NAMES = ('original_stop', 'queued_stop', 'standing_stop', 'current_stop', 'basket_stop',
                  'original_key', 'original', 'origin_stop', 'origin')
ALTERNATIVE_NAMES = ('alternative_stop', 'alternate_stop', 'route_stop', 'bamboo_stop',
                     'alternative_key', 'alternative', 'alternate', 'reroute_stop', 'fallback_stop')
LINKED_RECEIPT_NAMES = ('decision_receipt', 'linked_receipt', 'standing_receipt', 'source_receipt')
REF_NAMES = ('observation_refs', 'refs', 'reference_ids', 'observation_ids', 'original_ids',
             'observation_numbers', 'sample_refs', 'samples', 'history_refs')
OBSERVATIONS_NAMES = ('observations', 'observation_details', 'records')
CONNECTION_AT_NAMES = ('connection_at', 'shuttle_at', 'feeder_at', 'transfer_at', 'deadline_at',
                        'connection_time', 'shuttle_time', 'deadline')
HEADWAY_NAMES = ('connection_headway_seconds', 'headway_seconds', 'shift_seconds',
                 'connection_headway', 'headway_minutes')
REBOOK_NAMES = ('rebookable', 'can_rebook', 'ticket_changeable', 'changeable', 'rebook')
WALKIN_COUNT_NAMES = ('walkin_count', 'scattered_count', 'individual_count', 'walk_ins')
DELAY_NAMES = ('start_delay_seconds', 'delay_seconds', 'offset_seconds', 'late_seconds',
               'start_offset')
DELAY_MIN_NAMES = ('start_delay_minutes', 'delay_minutes', 'late_minutes', 'offset_minutes')
LANE_NAMES = ('lane', 'lane_id')
ACCESS_NAMES = ('accessible', 'accessibility_required', 'step_free')
SLOT_NAMES = ('slot', 'slot_start', 'start_second')
LEFT_NAMES = ('minutes_left', 'remaining_minutes', 'budget_minutes')
PREVIOUS_NAMES = ('previous', 'visited_crafts', 'already_visited')

TIER_ALIASES = {
    'small': strategy.SMALL_TIER,
    'small-group': strategy.SMALL_TIER,
    'under-eight': strategy.SMALL_TIER,
    'under8': strategy.SMALL_TIER,
    'under-8': strategy.SMALL_TIER,
    'eight-or-less': strategy.SMALL_TIER,
    'eight-and-below': strategy.SMALL_TIER,
    'le8': strategy.SMALL_TIER,
    'lt8': strategy.SMALL_TIER,
    'tier-small': strategy.SMALL_TIER,
    'twelve': strategy.TWELVE_TIER,
    'twelve-person': strategy.TWELVE_TIER,
    'twelve-people': strategy.TWELVE_TIER,
    'large': strategy.TWELVE_TIER,
    'large-group': strategy.TWELVE_TIER,
    'big-group': strategy.TWELVE_TIER,
    'large-12': strategy.TWELVE_TIER,
    'large-twelve': strategy.TWELVE_TIER,
    'big-12': strategy.TWELVE_TIER,
    'tier-twelve': strategy.TWELVE_TIER,
    'party-12': strategy.TWELVE_TIER,
    'size-12': strategy.TWELVE_TIER,
}


def configure(db):
    db.execute(f'''CREATE TABLE IF NOT EXISTS {REVIEW_TABLE}(
        review_id TEXT PRIMARY KEY,
        scope TEXT NOT NULL,
        at INTEGER NOT NULL,
        party_size INTEGER NOT NULL,
        tier TEXT NOT NULL,
        original_stop TEXT NOT NULL,
        alternative_stop TEXT NOT NULL,
        decision TEXT NOT NULL,
        selected TEXT NOT NULL,
        request_hash TEXT NOT NULL,
        result TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )''')
    # Original receipts issued before this feature carried no tier columns;
    # add them idempotently so every historical observation stays re-queryable.
    columns = {row['name'] for row in db.execute('PRAGMA table_info(dispatch_receipt)')}
    if 'party_size' not in columns:
        db.execute('ALTER TABLE dispatch_receipt ADD COLUMN party_size INTEGER')
    if 'party_tier' not in columns:
        db.execute('ALTER TABLE dispatch_receipt ADD COLUMN party_tier TEXT')
    db.execute('CREATE INDEX IF NOT EXISTS idx_dispatch_receipt_tier '
               'ON dispatch_receipt(scope, epoch, party_tier)')
    db.execute('CREATE INDEX IF NOT EXISTS idx_outcome_receipt_label ON outcome(receipt, label)')


def pick(data, names):
    for name in names:
        if isinstance(data, dict) and name in data and data[name] is not None:
            return data[name]
    return None


def normalize_tier(value, size=None):
    if value is None:
        return strategy.tier_for_size(size) if isinstance(size, int) else strategy.OTHER_TIER
    if isinstance(value, bool):
        raise ValueError('party tier must be a tier code or size')
    if isinstance(value, int):
        return strategy.tier_for_size(value)
    if not isinstance(value, str) or not value.strip():
        raise ValueError('party tier must be text')
    cleaned = re.sub(r'[^a-z0-9]+', '-', value.strip().casefold()).strip('-')
    if cleaned in TIER_ALIASES:
        return TIER_ALIASES[cleaned]
    match = re.search(r'(\d+)', cleaned)
    if match:
        return strategy.tier_for_size(int(match.group(1)))
    raise ValueError(f'unknown party tier: {value}')


def boolean(value, label, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if type(value) is int and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().casefold()
        if lowered in ('true', 'yes', '1', 'rebook', 'changeable', 'allowed'):
            return True
        if lowered in ('false', 'no', '0', 'not-allowed'):
            return False
    raise ValueError(f'{label} must be a boolean')


def _optional_identifier(value, label):
    if value is None:
        return None
    return identifier(value, label)


def parse_request(data):
    if not isinstance(data, dict):
        raise ValueError('large-group route review request must be an object')
    review_id = identifier(pick(data, REVIEW_ID_NAMES), 'review_id')
    scope = identifier(pick(data, SCOPE_NAMES), 'scope')
    at = integer(pick(data, AT_NAMES), 'at')
    party_size = integer(pick(data, PARTY_NAMES), 'party_size', 1, 200)
    tier_value = pick(data, TIER_NAMES)
    tier = normalize_tier(tier_value, party_size)
    original_stop = identifier(pick(data, ORIGINAL_NAMES), 'original_stop')
    alternative_raw = pick(data, ALTERNATIVE_NAMES)
    alternative_stop = _optional_identifier(alternative_raw, 'alternative_stop')
    linked_receipt = _optional_identifier(pick(data, LINKED_RECEIPT_NAMES), 'decision_receipt')

    lane_raw = pick(data, LANE_NAMES)
    lane = identifier(lane_raw, 'lane') if lane_raw is not None else None
    accessible_raw = pick(data, ACCESS_NAMES)
    accessible = strategy.switch(accessible_raw, 'accessible') if accessible_raw is not None else None
    slot_raw = pick(data, SLOT_NAMES)
    slot = integer(slot_raw, 'slot', 0, 86399) if slot_raw is not None else None
    left_raw = pick(data, LEFT_NAMES)
    minutes_left = integer(left_raw, 'minutes_left', 1, 1440) if left_raw is not None else 90
    previous_raw = pick(data, PREVIOUS_NAMES)
    previous = strategy.identifiers(previous_raw, 'previous') if previous_raw else []

    connection_at_raw = pick(data, CONNECTION_AT_NAMES)
    connection_at = integer(connection_at_raw, 'connection_at', 0, 86399) \
        if connection_at_raw is not None else None
    headway_seconds_raw = pick(data, HEADWAY_NAMES)
    headway_minutes_raw = data.get('headway_minutes')
    if headway_minutes_raw is not None:
        headway_seconds = integer(headway_minutes_raw, 'headway_minutes', 1, 1440) * 60
    elif headway_seconds_raw is None:
        headway_seconds = 1800
    else:
        headway_seconds = integer(headway_seconds_raw, 'headway_seconds', 1, 86400)
    rebookable = boolean(pick(data, REBOOK_NAMES), 'rebookable', True)
    walkin_raw = pick(data, WALKIN_COUNT_NAMES)
    walkin_count = integer(walkin_raw, 'walkin_count', 0, 10000) if walkin_raw is not None else 0

    delay_seconds_raw = pick(data, DELAY_NAMES)
    delay_minutes_raw = pick(data, DELAY_MIN_NAMES)
    explicit_delay = None
    if delay_seconds_raw is not None:
        explicit_delay = integer(delay_seconds_raw, 'start_delay_seconds', 0, 86400)
    elif delay_minutes_raw is not None:
        explicit_delay = integer(delay_minutes_raw, 'start_delay_minutes', 0, 1440) * 60

    refs = parse_refs(data)
    overrides = parse_overrides(data)
    strict_refs = boolean(data.get('strict_refs'), 'strict_refs', False)
    weights = parse_weights(data.get('loss_weights'))

    return {
        'review_id': review_id, 'scope': scope, 'at': at, 'party_size': party_size, 'tier': tier,
        'original_stop': original_stop, 'alternative_stop': alternative_stop,
        'linked_receipt': linked_receipt, 'lane': lane, 'accessible': accessible,
        'slot': slot if slot is not None else at % 86400, 'minutes_left': minutes_left,
        'previous': previous, 'connection_at': connection_at,
        'headway_seconds': headway_seconds, 'rebookable': rebookable,
        'walkin_count': walkin_count, 'explicit_delay_seconds': explicit_delay,
        'refs': refs, 'overrides': overrides, 'strict_refs': strict_refs, 'weights': weights,
    }


def parse_refs(data):
    raw = pick(data, REF_NAMES)
    if raw is None:
        return []
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_REFS:
        raise ValueError(f'observation_refs must contain 1–{MAX_REFS} identifiers')
    refs = []
    for item in raw:
        if isinstance(item, str):
            value = identifier(item, 'observation reference')
            refs.append({'id': value, 'receipt': value, 'event': value})
        elif isinstance(item, dict):
            ref_id = pick(item, ('id', 'ref', 'reference', 'number', 'observation', 'receipt', 'event'))
            if not isinstance(ref_id, str):
                raise ValueError('Each observation reference needs an original identifier')
            ref_id = identifier(ref_id, 'observation reference')
            refs.append({
                'id': ref_id,
                'receipt': _optional_identifier(pick(item, ('receipt', 'receipt_id', 'receipt_no')), 'receipt'),
                'event': _optional_identifier(pick(item, ('event', 'event_id', 'event_no')), 'event'),
            })
        else:
            raise ValueError('Observation references must be identifier strings or objects')
    return refs


def parse_overrides(data):
    overrides = {}
    raw_observations = pick(data, OBSERVATIONS_NAMES)
    if isinstance(raw_observations, list):
        for item in raw_observations:
            if not isinstance(item, dict):
                continue
            ref_id = pick(item, ('id', 'ref', 'receipt', 'event', 'number'))
            if not isinstance(ref_id, str):
                continue
            overrides[ref_id] = {
                'party_size': item.get('party_size') or item.get('group_size') or item.get('size'),
                'tier': item.get('party_tier') or item.get('tier') or item.get('band'),
                'route': item.get('route') or item.get('stop') or item.get('key') or item.get('item'),
            }
    for map_name, size_key, tier_key in (('party_sizes', 'size', None),
                                         ('tier_by_ref', None, 'tier'),
                                         ('tiers', None, 'tier')):
        mapping = data.get(map_name)
        if isinstance(mapping, dict):
            for ref_id, value in mapping.items():
                entry = overrides.setdefault(ref_id, {})
                if size_key and isinstance(value, int):
                    entry['party_size'] = value
                if tier_key:
                    entry['tier'] = value
    return overrides


def parse_weights(raw):
    defaults = {'early_exit': 100.0, 'delay_per_minute': 2.0, 'rebook': 0.0,
                'walkin_shift': 20.0}
    if raw is None:
        return defaults
    if not isinstance(raw, dict):
        raise ValueError('loss_weights must be an object')
    weights = dict(defaults)
    for key in weights:
        if key in raw and raw[key] is not None:
            value = raw[key]
            if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
                raise ValueError(f'loss_weights.{key} must be a non-negative number')
            weights[key] = float(value)
    return weights


def resolve_observations(db, request):
    """Load the original observations by their receipt/event numbers.

    Nothing is inserted here: the morning samples are re-read from
    ``dispatch_receipt``/``outcome`` exactly under their original numbers.
    """
    refs = request['refs']
    if not refs:
        return [], []
    receipt_ids, event_ids = set(), set()
    for ref in refs:
        receipt_ids.add(ref['receipt'] or ref['id'])
        event_ids.add(ref['event'] or ref['id'])
    rows_by_receipt = {}
    if receipt_ids:
        marks = ','.join('?' for _ in receipt_ids)
        rows = db.execute(
            f'''SELECT r.receipt,r.scope,r.segment AS lane,r.epoch,r.at AS exposed_at,r.item,
                       r.party_size,r.party_tier,o.event,o.label,o.at AS outcome_at,o.received
                FROM dispatch_receipt r LEFT JOIN outcome o ON o.receipt=r.receipt
                WHERE r.receipt IN ({marks})''', tuple(sorted(receipt_ids))).fetchall()
        for row in rows:
            rows_by_receipt[row['receipt']] = row
    if event_ids:
        marks = ','.join('?' for _ in event_ids)
        rows = db.execute(
            f'''SELECT r.receipt,r.scope,r.segment AS lane,r.epoch,r.at AS exposed_at,r.item,
                       r.party_size,r.party_tier,o.event,o.label,o.at AS outcome_at,o.received
                FROM outcome o JOIN dispatch_receipt r ON r.receipt=o.receipt
                WHERE o.event IN ({marks})''', tuple(sorted(event_ids))).fetchall()
        for row in rows:
            rows_by_receipt[row['receipt']] = row

    observations, resolved_ids, missing = [], set(), []
    for ref in refs:
        ref_id = ref['id']
        row = None
        if ref['receipt'] in rows_by_receipt:
            row = rows_by_receipt[ref['receipt']]
        elif ref['event']:
            # An event-number reference resolves through the event join above.
            for candidate in rows_by_receipt.values():
                if candidate['event'] == ref['event'] or candidate['receipt'] == ref['id']:
                    row = candidate
                    break
        elif ref_id in rows_by_receipt:
            row = rows_by_receipt[ref_id]
        if row is None:
            missing.append(ref_id)
            continue
        resolved_ids.add(ref_id)
        override = request['overrides'].get(ref_id, {})
        size = row['party_size']
        if override.get('party_size') is not None:
            size = integer(override['party_size'], 'party_size', 1, 200)
        tier = row['party_tier']
        if override.get('tier') is not None:
            tier = normalize_tier(override['tier'], size)
        if tier is None and isinstance(size, int):
            tier = strategy.tier_for_size(size)
        route = override.get('route') or row['item']
        observations.append({
            'id': row['event'] or row['receipt'],
            'receipt': row['receipt'],
            'event': row['event'],
            'scope': row['scope'],
            'lane': row['lane'],
            'epoch': row['epoch'],
            'exposed_at': row['exposed_at'],
            'route': route,
            'stop': route,
            'party_size': size,
            'tier': tier or strategy.OTHER_TIER,
            'label': row['label'],
            'state': 'labeled' if row['label'] in strategy.LABELS else 'pending',
            'outcome_at': row['outcome_at'],
            'received': row['received'],
        })
    # De-duplicate observations reached through both receipt and event refs.
    unique = {obs['receipt']: obs for obs in observations}
    observations = sorted(unique.values(), key=lambda obs: (obs['exposed_at'] or 0, obs['receipt']))
    return observations, sorted(set(missing))


def scope_observations(db, scope, epoch=None, at=None):
    """Set-based read used by the bounded summary (and ref-less reviews)."""
    sql = '''SELECT r.receipt,r.scope,r.segment AS lane,r.epoch,r.at AS exposed_at,r.item,
                    r.party_size,r.party_tier,o.event,o.label,o.at AS outcome_at,o.received
             FROM dispatch_receipt r LEFT JOIN outcome o ON o.receipt=r.receipt'''
    clauses, args = ['r.scope=?', 'r.item IS NOT NULL'], [scope]
    if epoch is not None:
        clauses.append('r.epoch=?')
        args.append(epoch)
    if at is not None:
        clauses.append('(o.received IS NULL OR o.received<=?)')
        args.append(at)
    sql += ' WHERE ' + ' AND '.join(clauses) + ' ORDER BY r.seq'
    rows = db.execute(sql, tuple(args)).fetchall()
    observations = []
    for row in rows:
        size, tier = row['party_size'], row['party_tier']
        if tier is None and isinstance(size, int):
            tier = strategy.tier_for_size(size)
        observations.append({
            'id': row['event'] or row['receipt'], 'receipt': row['receipt'], 'event': row['event'],
            'scope': row['scope'], 'lane': row['lane'], 'epoch': row['epoch'],
            'exposed_at': row['exposed_at'], 'route': row['item'], 'stop': row['item'],
            'party_size': size, 'tier': tier or strategy.OTHER_TIER,
            'label': row['label'],
            'state': 'labeled' if row['label'] in strategy.LABELS else 'pending',
            'outcome_at': row['outcome_at'], 'received': row['received'],
        })
    return observations


def aggregate(observations, route, tier=None, min_sample=3):
    selected = [obs for obs in observations if obs['route'] == route
                and (tier is None or obs['tier'] == tier)
                and obs['label'] in strategy.LABELS]
    good = sum(1 for obs in selected if obs['label'] == strategy.LABELS[0])
    bad = sum(1 for obs in selected if obs['label'] == strategy.LABELS[1])
    labeled = good + bad
    pending = sum(1 for obs in observations if obs['route'] == route
                  and (tier is None or obs['tier'] == tier) and obs['label'] not in strategy.LABELS)
    counts = {strategy.LABELS[0]: good, strategy.LABELS[1]: bad}
    rate = events.rate(counts, strategy.LABELS, PRIOR_GOOD, PRIOR_BAD)
    return {
        'route': route, 'tier': tier, 'stayed_for_demo': good, 'left_early': bad,
        'labeled': labeled, 'pending': pending,
        'raw_rate': round(good / labeled, 5) if labeled else None,
        'rate': round(rate, 5), 'early_risk': round(1 - rate, 5),
        'sample_floor': min_sample, 'mature': labeled >= min_sample,
    }


def route_plan(db, request, active, key, config):
    """Latest source snapshot plus the rotation's own admissibility math."""
    view = live_sources.view(db, request['scope'], key, request['at'], active['ttl'])
    values = dict(view.get('values') or {})
    snapshot = {
        'key': key, 'state': view['state'], 'generation': view.get('generation'),
        'sequence': view.get('sequence'), 'schema': view.get('schema'),
        'observed_at': view.get('observed_at'), 'capacity': config['capacity'],
        'headcount': values.get('headcount'), 'ready': values.get('ready'),
        'delay': values.get('delay', 0) if isinstance(values.get('delay'), int) else 0,
        'remaining': (config['capacity'] - values['headcount'])
        if view['state'] == 'fresh' and isinstance(values.get('headcount'), int) else None,
    }
    wanted = {'segment': request['lane'] or (config['lanes'][0] if config.get('lanes') else ''),
              'from': request['slot'], 'duration': request['minutes_left'],
              'visitors': request['party_size'], 'accessible': bool(request['accessible']),
              'previous': request['previous']}
    # When the caller does not pin a lane, evaluate against the stop's first lane
    # only for the capacity/time math; lane filtering stays explicit below.
    if request['lane'] is None:
        wanted['segment'] = config['lanes'][0] if config.get('lanes') else wanted['segment']
    valid = strategy.available(config, view, wanted)
    reasons = []
    if view['state'] != 'fresh' or not values.get('ready'):
        reasons.append(f"source_{view['state'] or 'unavailable'}")
    if request['lane'] is not None and request['lane'] not in config['lanes']:
        reasons.append('lane_mismatch')
    if request['accessible'] is True and not config['accessible']:
        reasons.append('step_free_unavailable')
    if config['craft'] in request['previous']:
        reasons.append('craft_already_visited')
    if valid is None and not reasons:
        reasons.append('time_or_capacity_filter')
    plan = {'admissible': valid is not None and not reasons}
    if valid is not None:
        begin, free = valid
        end = begin + config['minutes'] * 60
        plan.update(planned_start=begin, planned_end=end, start_seconds=begin, end_seconds=end,
                    wait_minutes=round((begin - request['slot']) / 60, 3), seats_free=free,
                    seats_after_party=free - request['party_size'])
    else:
        plan.update(planned_start=None, planned_end=None, start_seconds=None, end_seconds=None,
                    wait_minutes=None, seats_free=None, seats_after_party=None)
    plan['filters'] = reasons
    snapshot['admissible'] = plan['admissible']
    return plan, snapshot


def connection_report(request, plan):
    deadline = request['connection_at']
    report = {'provided': deadline is not None, 'connection_at': deadline,
              'headway_seconds': request['headway_seconds'], 'rebookable': request['rebookable'],
              'walkin_count': request['walkin_count']}
    end = plan.get('end_seconds')
    if deadline is None or end is None:
        report.update(catches_connection=None, gap_seconds=None, rebook_required=False,
                      walkin_shifts_wait=0, walkin_wait_seconds=0,
                      viable_with_arrangement=plan['admissible'])
        return report
    gap = deadline - end
    catches = end <= deadline
    report.update(gap_seconds=gap, catches_connection=catches,
                  rebook_required=not catches,
                  walkin_shifts_wait=0 if catches else 1,
                  walkin_wait_seconds=0 if catches else request['headway_seconds'])
    # The organized large group holds changeable connection tickets; the
    # walk-in travellers attached to the same station still lose one shift.
    report['viable_with_arrangement'] = plan['admissible'] and (catches or request['rebookable'])
    return report


def loss_report(evidence, connection, plan, weights, role):
    early_risk = evidence['early_risk']
    delay_minutes = max(0.0, (plan.get('wait_minutes') or 0.0))
    schedule_cost = delay_minutes * weights['delay_per_minute']
    rebook_cost = weights['rebook'] if connection.get('rebook_required') else 0.0
    walkin_cost = connection.get('walkin_shifts_wait', 0) * weights['walkin_shift']
    evidence_cost = early_risk * weights['early_exit']
    total = round(evidence_cost + schedule_cost + rebook_cost + walkin_cost, 3)
    return {
        'role': role,
        'tier_rate': evidence['rate'],
        'early_risk': early_risk,
        'expected_early_groups': round(early_risk, 5),
        'evidence_loss': round(evidence_cost, 3),
        'delay_minutes': round(delay_minutes, 3),
        'schedule_loss': round(schedule_cost, 3),
        'rebook_loss': round(rebook_cost, 3),
        'walkin_shift_loss': round(walkin_cost, 3),
        'total_loss': total,
        'weights': weights,
    }


def evaluate_routes(db, request, active, observations):
    min_sample = int(active['settings'].get('min_sample', 3))
    reports = []
    for role, key in (('original', request['original_stop']),
                      ('alternative', request['alternative_stop'])):
        if key is None or key not in active['entries']:
            continue
        config = active['entries'][key]
        plan, snapshot = route_plan(db, request, active, key, config)
        connection = connection_report(request, plan)
        tier_evidence = aggregate(observations, key, request['tier'], min_sample)
        pooled = aggregate(observations, key, None, min_sample)
        weights = request['weights']
        loss = loss_report(tier_evidence, connection, plan, weights, role)
        loss['expected_early_people'] = round(tier_evidence['early_risk'] * request['party_size'], 3)
        # Explicit narrative offset overrides the wait-derived delay for the
        # schedule loss when the caller states the eight-minute shift.
        if role == 'alternative' and request['explicit_delay_seconds'] is not None:
            explicit_minutes = request['explicit_delay_seconds'] / 60
            loss['delay_minutes'] = round(explicit_minutes, 3)
            loss['schedule_loss'] = round(explicit_minutes * weights['delay_per_minute'], 3)
            loss['total_loss'] = round(loss['evidence_loss'] + loss['schedule_loss']
                                       + loss['rebook_loss'] + loss['walkin_shift_loss'], 3)
        review_score = round(tier_evidence['rate'] * 100
                             - loss['delay_minutes'] * weights['delay_per_minute']
                             - connection.get('walkin_shifts_wait', 0) * weights['walkin_shift'] / 10, 5)
        reports.append({
            'role': role, 'key': key, 'label': config.get('label', key), 'craft': config['craft'],
            'tier_evidence': tier_evidence, 'pooled_evidence': pooled,
            'plan': plan, 'capacity_record': snapshot, 'connection': connection,
            'loss': loss, 'review_score': review_score,
            'admissible': plan['admissible'] and connection['viable_with_arrangement'],
        })
    return reports


def choose_continuation(request, reports):
    feasible = [report for report in reports if report['admissible']]
    if not feasible:
        blocked = {r['key']: (r['plan'].get('filters') or ['source_or_capacity'])
                   for r in reports}
        raise ServiceError(409, 'no_viable_large_group_route',
                           f'Neither reviewed route is viable for the {request["tier"]} party: {blocked}')
    # New tier rule first: the tier-isolated stay rate decides; the voided
    # pooled ranking is never used. Connection certainty, delay and the stable
    # key order only break ties, so the continuation is always unique.
    ranked = sorted(feasible, key=lambda r: (
        -r['tier_evidence']['rate'],
        0 if r['connection'].get('catches_connection') else 1,
        r['plan'].get('start_seconds') if r['plan'].get('start_seconds') is not None else 10**9,
        r['key'],
    ))
    winner = ranked[0]
    loser = next((r for r in reports if r['key'] != winner['key']), None)
    decision = KEEP_ORIGINAL if winner['role'] == 'original' else SWITCH_ALTERNATIVE
    return winner, loser, ranked, decision


def _result_from_review(request, active, observations, missing, reports, winner, loser, ranked, decision):
    selected = winner['key']
    alternative_loss = None
    if loser is not None:
        alternative_loss = {
            'key': loser['key'], 'route': loser['key'], 'role': loser['role'],
            'decision_if_chosen': KEEP_ORIGINAL if loser['role'] == 'original' else SWITCH_ALTERNATIVE,
            **loser['loss'],
            'note': ('Loss recorded for the route not selected by this review; '
                     'the receipt states the other route\'s downside.'),
        }
    selected_cost = {
        'key': selected,
        'delay_minutes': winner['loss']['delay_minutes'],
        'start_offset_seconds': request['explicit_delay_seconds']
        if winner['role'] == 'alternative' else 0,
        'connection': winner['connection'],
        'loss': winner['loss'],
    }
    warnings, reasons, rules = [], [], []
    current_agg = winner['tier_evidence']
    if current_agg['labeled'] < current_agg['sample_floor']:
        warnings.append('tier_sample_below_floor')
        reasons.append(f"only {current_agg['labeled']} labeled {request['tier']} observations "
                       f"(floor {current_agg['sample_floor']}); smoothed estimates used")
    if winner['connection'].get('rebook_required'):
        warnings.append('connection_rebooking_required')
        reasons.append('selected route ends after the stated feeder; the group holds changeable tickets')
    if winner['connection'].get('walkin_shifts_wait'):
        warnings.append('walkin_wait_next_shift')
        reasons.append('walk-in travellers without rebookable tickets wait one connection shift')
    if decision == SWITCH_ALTERNATIVE:
        reasons.append('tier_isolated_evidence_favors_alternative')
    else:
        reasons.append('tier_isolated_evidence_favors_standing_route')
    rules.append({
        'code': 'population_tier_rule',
        'title': 'Parties are banded as small (<=8) and twelve; pooled ranking is void',
        'tier': request['tier'], 'party_size': request['party_size'],
        'small_max': strategy.SMALL_MAX_SIZE, 'twelve_size': strategy.TWELVE_SIZE,
        'verdict': request['tier'],
    })
    rules.append({
        'code': 'original_id_lookup',
        'title': 'Morning observations re-read by original receipt/event numbers; no new samples',
        'refs': len(request['refs']), 'resolved': len(observations), 'missing': missing,
        'verdict': 'resolved' if not missing else 'partial',
    })
    rules.append({
        'code': 'unique_continuation',
        'title': 'Tier rate then connection/delay/key tie-breaks yield exactly one route',
        'decision': decision, 'selected': selected,
        'ranked': [r['key'] for r in ranked],
    })

    route_rows = []
    for report in reports:
        route_rows.append({
            'key': report['key'], 'role': report['role'], 'craft': report['craft'],
            'decision': ('selected' if report['key'] == selected else 'alternative'),
            'score': report['review_score'],
            'tier_evidence': report['tier_evidence'],
            'pooled_evidence_voided': report['pooled_evidence'],
            'plan': report['plan'], 'capacity': report['capacity_record'],
            'connection': report['connection'], 'loss': report['loss'],
            'admissible': report['admissible'],
        })
    compact = [{'key': r['key'], 'score': round(r['tier_evidence']['rate'] * 100, 5),
                'review_score': r['review_score'], 'reason': 'large_group_tier_review',
                'tier_rate': r['tier_evidence']['rate'], 'selected_route': r['key'] == selected,
                'planned_start': r['plan'].get('planned_start'), 'seats': r['plan'].get('seats_free')}
               for r in ranked]
    return {
        'review_id': request['review_id'], 'run': request['review_id'], 'id': request['review_id'],
        'receipt': request['review_id'], 'review_receipt': request['review_id'],
        'scope': request['scope'], 'at': request['at'],
        'rule': 'large-group-route-review-v1',
        'party_size': request['party_size'], 'tier': request['tier'],
        'party_tier': request['tier'], 'group_tier': request['tier'], 'size_tier': request['tier'],
        'original_stop': request['original_stop'], 'queued_stop': request['original_stop'],
        'standing_stop': request['original_stop'], 'current_stop': request['original_stop'],
        'alternative_stop': request['alternative_stop'], 'route_stop': request['alternative_stop'],
        'linked_receipt': request['linked_receipt'],
        'decision': decision, 'decision_code': decision, 'outcome': decision, 'choice': decision,
        'route_decision': decision, 'verdict': decision,
        'continuation': selected, 'unique_continuation': selected, 'next_stop': selected,
        'destination': selected, 'destination_stop': selected, 'final_destination': selected,
        'final_stop': selected, 'selected': selected, 'target': selected, 'winner': selected,
        'chosen_stop': selected, 'selected_route': selected,
        'kept_original': decision == KEEP_ORIGINAL,
        'switched_alternative': decision == SWITCH_ALTERNATIVE,
        'routes': route_rows, 'ranked': [r['key'] for r in ranked], 'results': compact,
        'ranking': compact,
        'observations': observations, 'evidence': observations, 'samples': observations,
        'refs': [ref['id'] for ref in request['refs']],
        'resolved_refs': len(observations), 'missing_refs': missing,
        'alternative_loss': alternative_loss, 'other_route_loss': alternative_loss,
        'loss_of_other_route': alternative_loss, 'counterparty_loss': alternative_loss,
        'selected_cost': selected_cost, 'chosen_route_cost': selected_cost,
        'tradeoff': {
            'connection_at': request['connection_at'], 'headway_seconds': request['headway_seconds'],
            'rebookable': request['rebookable'], 'walkin_count': request['walkin_count'],
            'explicit_delay_seconds': request['explicit_delay_seconds'],
        },
        'warnings': warnings, 'warning': warnings[0] if warnings else None,
        'flags': sorted(set(warnings + ([SWITCH_ALTERNATIVE] if decision == SWITCH_ALTERNATIVE else []))),
        'reasons': reasons, 'rules': rules,
        'edition': active['edition'], 'epoch': active['epoch'],
        'reused': False,
    }


def review(db, data):
    request = parse_request(data)
    active = editions.active(db)
    if request['at'] < active['event_time']:
        raise ServiceError(409, 'review_before_head', 'The review predates the active edition')
    if request['original_stop'] not in active['entries']:
        raise ValueError('original_stop must identify a stop in the active rotation edition')
    if request['alternative_stop'] is None:
        others = sorted(key for key in active['entries'] if key != request['original_stop'])
        request['alternative_stop'] = others[0] if others else None
    if request['alternative_stop'] is not None and request['alternative_stop'] not in active['entries']:
        raise ValueError('alternative_stop must identify a stop in the active rotation edition')
    if request['alternative_stop'] == request['original_stop']:
        raise ValueError('alternative_stop must differ from original_stop')

    signature = payload_hash(request)
    previous = db.execute(f'SELECT request_hash,result FROM {REVIEW_TABLE} WHERE review_id=?',
                          (request['review_id'],)).fetchone()
    if previous is not None:
        if previous['request_hash'] != signature:
            raise ServiceError(409, 'large_group_review_conflict',
                               'This review identifier was already used for different inputs')
        stored = json.loads(previous['result'])
        return {**stored, 'reused': True}

    if request['refs']:
        observations, missing = resolve_observations(db, request)
        if request['strict_refs'] and missing:
            raise ServiceError(404, 'unknown_observation_ref',
                               f'Original observation numbers not found: {sorted(missing)}')
        if not observations and missing:
            raise ServiceError(404, 'unknown_observation_ref',
                               f'None of the original observation numbers were found: {sorted(missing)}')
    else:
        observations = scope_observations(db, request['scope'], active['epoch'], request['at'])
        missing = []

    reports = evaluate_routes(db, request, active, observations)
    winner, loser, ranked, decision = choose_continuation(request, reports)
    result = _result_from_review(request, active, observations, missing, reports, winner, loser,
                                 ranked, decision)
    serialized = encode(result)
    try:
        db.execute(f'''INSERT INTO {REVIEW_TABLE}(
                review_id,scope,at,party_size,tier,original_stop,alternative_stop,
                decision,selected,request_hash,result)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)''', (
                result['review_id'], result['scope'], result['at'], result['party_size'],
                result['tier'], result['original_stop'], result['alternative_stop'],
                result['decision'], result['selected'], signature, serialized))
    except sqlite3.IntegrityError:
        raced = db.execute(f'SELECT request_hash,result FROM {REVIEW_TABLE} WHERE review_id=?',
                           (request['review_id'],)).fetchone()
        if raced is None:
            raise
        if raced['request_hash'] != signature:
            raise ServiceError(409, 'large_group_review_conflict',
                               'This review identifier was already used for different inputs')
        return {**json.loads(raced['result']), 'reused': True}
    return {**result, 'reused': False}


def read_review(db, data):
    review_id = identifier(pick(data, REVIEW_ID_NAMES) or data.get('review_id'), 'review_id')
    row = db.execute(f'SELECT * FROM {REVIEW_TABLE} WHERE review_id=?', (review_id,)).fetchone()
    if row is None:
        raise ServiceError(404, 'large_group_review_not_found', 'Large-group route review does not exist')
    stored = json.loads(row['result'])
    return {**stored, 'review_id': row['review_id'], 'created_at': row['created_at'], 'reused': False}


def list_reviews(db, data):
    limit = integer(data.get('limit', 25), 'limit', 1, 100)
    scope = data.get('scope')
    scope = identifier(scope, 'scope') if scope is not None else None
    sql = f'''SELECT review_id,scope,at,party_size,tier,original_stop,alternative_stop,
                     decision,selected,created_at FROM {REVIEW_TABLE}'''
    args = []
    if scope is not None:
        sql += ' WHERE scope=?'
        args.append(scope)
    sql += ' ORDER BY rowid DESC LIMIT ?'
    args.append(limit)
    items = [dict(row) for row in db.execute(sql, tuple(args)).fetchall()]
    return {'reviews': items, 'items': items, 'count': len(items)}


def summarize(db, data):
    scope = identifier(data['scope'], 'scope')
    at = integer(data['at'], 'at') if data.get('at') is not None else None
    epoch = integer(data['epoch'], 'epoch', 1) if data.get('epoch') is not None else None
    if epoch is None:
        epoch = editions.active(db)['epoch']
    elif db.execute('SELECT 1 FROM transition WHERE epoch=?', (epoch,)).fetchone() is None:
        raise ServiceError(404, 'unknown_epoch', 'The requested publication epoch has not existed')
    tier_raw = pick(data, TIER_NAMES)
    tier = normalize_tier(tier_raw) if tier_raw is not None else None
    route = data.get('route') or data.get('stop') or data.get('key')
    route = identifier(route, 'route') if route is not None else None
    limit = integer(data.get('limit', DEFAULT_LIMIT), 'limit', 1, MAX_LIMIT)
    after = integer(data.get('after', 0), 'after', 0)

    observations = scope_observations(db, scope, epoch, at)
    if tier is not None:
        observations = [obs for obs in observations if obs['tier'] == tier]
    if route is not None:
        observations = [obs for obs in observations if obs['route'] == route]

    by_tier, by_route = {}, {}
    for obs in observations:
        tier_bucket = by_tier.setdefault(obs['tier'], {'tier': obs['tier'], 'labeled': 0,
                                                       'stayed_for_demo': 0, 'left_early': 0,
                                                       'pending': 0, 'count': 0})
        route_bucket = by_route.setdefault(obs['route'], {'route': obs['route'], 'labeled': 0,
                                                          'stayed_for_demo': 0, 'left_early': 0,
                                                          'pending': 0, 'count': 0})
        for bucket in (tier_bucket, route_bucket):
            bucket['count'] += 1
            if obs['label'] in strategy.LABELS:
                bucket['labeled'] += 1
                bucket[obs['label']] += 1
            else:
                bucket['pending'] += 1
    for bucket in list(by_tier.values()) + list(by_route.values()):
        bucket['rate'] = events.rate(
            {strategy.LABELS[0]: bucket['stayed_for_demo'],
             strategy.LABELS[1]: bucket['left_early']},
            strategy.LABELS, PRIOR_GOOD, PRIOR_BAD)

    page = [obs for obs in observations if obs['receipt']][after:]
    total = len(observations)
    items = page[:limit]
    return {
        'scope': scope, 'epoch': epoch, 'at': at, 'tier': tier, 'route': route,
        'total': total, 'returned': len(items), 'limit': limit, 'after': after,
        'has_more': total > after + len(items),
        'labeled': sum(1 for obs in observations if obs['label'] in strategy.LABELS),
        'pending': sum(1 for obs in observations if obs['label'] not in strategy.LABELS),
        'by_tier': sorted(by_tier.values(), key=lambda row: row['tier']),
        'by_route': sorted(by_route.values(), key=lambda row: row['route']),
        'aggregates': sorted(by_route.values(), key=lambda row: row['route']),
        'items': items, 'observations': items,
    }


def lookup(db, data):
    """Re-read named original observations by their original numbers."""
    if not isinstance(data, dict) or not isinstance(data.get('scope'), str):
        raise ValueError('scope must be text')
    request = {'refs': parse_refs(data), 'overrides': parse_overrides(data)}
    observations, missing = resolve_observations(db, request)
    return {'scope': data['scope'], 'observations': observations, 'items': observations,
            'resolved': len(observations), 'missing_refs': missing}


# Descriptive aliases for callers that prefer other vocabulary.
issue_review = review
run_review = review
review_route = review
review_large_group = review
get_review = read_review
read_route_review = read_review
list_review_records = list_reviews
summary = summarize
summarize_observations = summarize
read_summary = summarize
