"""Regression tests for the large-group route review (大团路线复核).

Covers the updated size-tier rule (<=8 / twelve), re-query of the original
morning observations by their original numbers, idempotent retries that add
no samples, a unique continuation with the rejected route's loss receipt,
action/field aliases, the narrative scenario fixture/CLI and the 200-row
summary latency contract (under one second).
"""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain import large_group, strategy, workflow
from service.errors import ServiceError
from service.http_api import ApiServer
from service.scenario import load_steps, play
from tests import FIXTURE_DIRECTORY

REVIEW_ACTION = 'review-large-group-route'
SUMMARY_ACTION = 'summarize-large-group-observations'
REVIEW_FIXTURE = FIXTURE_DIRECTORY / 'large-group-route-review.json'
REPO_ROOT = Path(__file__).resolve().parents[1]


class LargeGroupSetup:
    def start(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / 'large-group.sqlite3'
        self.app = Application(self.database, workflow.configure, workflow.ACTIONS,
                                workflow.REPLAY_ACTIONS)
        self.scope = 'market-street'
        self.ctx = {'scope': self.scope, 'lane': 'lane-2', 'slot': 52200,
                    'minutes_left': 90, 'accessible': True, 'previous': []}
        self.stage_narrative()

    def invoke(self, action, data):
        return self.app.dispatch(action, data)[0]

    def stage_narrative(self):
        self.invoke('stage-craft-rotation', {
            'name': 'large-group-narrative', 'baseline': 'basket-stop', 'ttl': 600,
            'budget': 200, 'min_sample': 3, 'scope_floor': 1, 'holdout_bp': 0,
            'entries': [
                {'key': 'basket-stop', 'label': 'zhilan basket stall', 'craft': 'basket',
                 'lanes': ['lane-2'], 'from': 52200, 'until': 53700, 'duration_minutes': 10,
                 'capacity': 60, 'accessible': True},
                {'key': 'bamboo-stop', 'label': 'zhubian bamboo stall', 'craft': 'bamboo',
                 'lanes': ['lane-2'], 'from': 52680, 'until': 54000, 'duration_minutes': 10,
                 'capacity': 24, 'accessible': True},
            ]})
        self.invoke('publish-craft-rotation', {'edition': 1, 'epoch': 0, 'at': 80})
        for key in ('basket-stop', 'bamboo-stop'):
            self.invoke('bind-demo-host', {'scope': self.scope, 'key': key,
                                           'expected_generation': 0, 'at': 90})
        self.invoke('ingest-demonstrator-checkin', {
            'scope': self.scope, 'key': 'basket-stop', 'generation': 1, 'sequence': 1,
            'schema': 1, 'at': 100, 'payload': {'present': True, 'visitors': 10}})
        self.invoke('ingest-demonstrator-checkin', {
            'scope': self.scope, 'key': 'bamboo-stop', 'generation': 1, 'sequence': 1,
            'schema': 2, 'at': 100,
            'payload': {'accepting': True, 'current_people': 3, 'minutes_delayed': 0}})

        self.small_refs, self.basket_large_events, self.bamboo_large_refs = [], [], []
        for i, size in enumerate((2, 4, 6, 8, 4, 6, 8, 4), 1):
            rid = f'morning-basket-small-{i:02d}'
            self.small_refs.append(rid)
            self.invoke('suggest-next-craft-stop',
                       {**self.ctx, 'at': 101, 'receipt': rid, 'party_size': size})
            self.invoke('record-demo-transfer',
                        {'receipt': rid, 'event': f'ev-basket-small-{i:02d}', 'at': 102,
                         'received': 102, 'label': strategy.LABELS[0]})
        for i in (1, 2):
            rid = f'morning-basket-large-{i:02d}'
            event = f'ev-basket-large-{i:02d}'
            self.basket_large_events.append(event)
            picked = self.invoke('suggest-next-craft-stop',
                                {**self.ctx, 'at': 103, 'receipt': rid, 'party_size': 12})
            self.assertEqual(picked['selected'], 'basket-stop')
            self.invoke('record-demo-transfer',
                        {'receipt': rid, 'event': event, 'at': 105, 'received': 105,
                         'label': strategy.LABELS[1]})
        self.invoke('ingest-demonstrator-checkin', {
            'scope': self.scope, 'key': 'basket-stop', 'generation': 1, 'sequence': 2,
            'schema': 77, 'at': 106, 'payload': {'accepting': True}})
        for i, label, at in ((1, strategy.LABELS[0], 107), (2, strategy.LABELS[1], 108)):
            rid = f'morning-bamboo-large-{i:02d}'
            self.bamboo_large_refs.append(rid)
            picked = self.invoke('suggest-next-craft-stop',
                                 {**self.ctx, 'at': at, 'receipt': rid, 'party_size': 12})
            self.assertEqual(picked['selected'], 'bamboo-stop')
            self.invoke('record-demo-transfer',
                        {'receipt': rid, 'event': f'ev-bamboo-large-{i:02d}', 'at': at + 2,
                         'received': at + 2, 'label': label})
        self.invoke('ingest-demonstrator-checkin', {
            'scope': self.scope, 'key': 'basket-stop', 'generation': 1, 'sequence': 3,
            'schema': 2, 'at': 112,
            'payload': {'accepting': True, 'current_people': 10, 'minutes_delayed': 0}})
        self.third = self.invoke('suggest-next-craft-stop',
                                 {**self.ctx, 'at': 130, 'receipt': 'third-batch-twelve',
                                  'party_size': 12})
        self.assertEqual(self.third['selected'], 'basket-stop')
        self.refs = self.small_refs + self.basket_large_events + self.bamboo_large_refs

    def review_data(self, review_id='review-third-batch-12', **overrides):
        data = {
            'review_id': review_id, 'scope': self.scope, 'at': 140, 'party_size': 12,
            'original_stop': 'basket-stop', 'alternative_stop': 'bamboo-stop',
            'linked_receipt': 'third-batch-twelve', 'lane': 'lane-2', 'accessible': True,
            'slot': 52200, 'minutes_left': 90, 'connection_at': 53100,
            'start_delay_seconds': 480, 'rebookable': True, 'observation_refs': self.refs,
        }
        data.update(overrides)
        return data

    def counts(self):
        with self.app.storage.connection() as db:
            return {
                'reviews': db.execute(
                    f'SELECT count(*) FROM {large_group.REVIEW_TABLE}').fetchone()[0],
                'outcomes': db.execute('SELECT count(*) FROM outcome').fetchone()[0],
                'receipts': db.execute('SELECT count(*) FROM dispatch_receipt').fetchone()[0],
            }


class LargeGroupRouteTests(LargeGroupSetup, unittest.TestCase):
    def setUp(self):
        self.start()

    def test_tier_rule_bands(self):
        self.assertEqual(strategy.tier_for_size(1), 'small')
        self.assertEqual(strategy.tier_for_size(8), 'small')
        self.assertEqual(strategy.tier_for_size(9), 'other')
        self.assertEqual(strategy.tier_for_size(12), 'twelve')
        self.assertEqual(large_group.normalize_tier('Large-12'), 'twelve')
        self.assertEqual(large_group.normalize_tier('under-eight'), 'small')

    def test_narrative_review_chooses_bamboo_and_states_basket_loss(self):
        result = self.invoke(REVIEW_ACTION, self.review_data())
        self.assertFalse(result['reused'])
        self.assertEqual(result['decision'], large_group.SWITCH_ALTERNATIVE)
        self.assertEqual(result['selected'], 'bamboo-stop')
        self.assertEqual(result['unique_continuation'], 'bamboo-stop')
        self.assertEqual(result['final_destination'], 'bamboo-stop')
        self.assertTrue(result['switched_alternative'])
        self.assertFalse(result['kept_original'])
        self.assertEqual(result['tier'], 'twelve')
        self.assertEqual(result['resolved_refs'], 12)
        self.assertEqual(result['missing_refs'], [])
        self.assertEqual(result['ranked'], ['bamboo-stop', 'basket-stop'])

        by_key = {row['key']: row for row in result['routes']}
        basket = by_key['basket-stop']
        bamboo = by_key['bamboo-stop']
        # New tier rule: twelve-person evidence, not the pooled morning ranking.
        self.assertEqual(basket['tier_evidence']['left_early'], 2)
        self.assertEqual(basket['tier_evidence']['stayed_for_demo'], 0)
        self.assertAlmostEqual(basket['tier_evidence']['rate'], 1 / 3, places=4)
        self.assertEqual(bamboo['tier_evidence']['stayed_for_demo'], 1)
        self.assertEqual(bamboo['tier_evidence']['left_early'], 1)
        self.assertAlmostEqual(bamboo['tier_evidence']['rate'], 0.5, places=4)
        # The voided pooled ranking would have favored basket (8 small successes).
        self.assertAlmostEqual(basket['pooled_evidence_voided']['rate'], 5 / 7, places=4)

        # Schedule/connection facts are carried on the chosen bamboo route.
        self.assertFalse(bamboo['connection']['catches_connection'])
        self.assertTrue(bamboo['connection']['rebook_required'])
        self.assertEqual(bamboo['connection']['walkin_shifts_wait'], 1)
        self.assertTrue(bamboo['connection']['viable_with_arrangement'])
        self.assertTrue(basket['connection']['catches_connection'])

        # The receipt explicitly states the rejected basket route's loss.
        loss = result['alternative_loss']
        self.assertEqual(loss['key'], 'basket-stop')
        self.assertEqual(loss['role'], 'original')
        self.assertAlmostEqual(loss['early_risk'], 2 / 3, places=4)
        self.assertAlmostEqual(loss['expected_early_people'], 8.0, places=3)
        self.assertGreater(loss['total_loss'], 0)
        self.assertIn('evidence_loss', loss)
        self.assertEqual(result['other_route_loss']['key'], 'basket-stop')
        self.assertIn('connection_rebooking_required', result['warnings'])
        self.assertIn('walkin_wait_next_shift', result['warnings'])
        # Original numbers are preserved on every resolved observation.
        ids = {obs['receipt'] for obs in result['observations']}
        self.assertIn('morning-basket-small-01', ids)
        self.assertIn('morning-basket-large-01', ids)  # reached via event id ref
        self.assertIn('morning-bamboo-large-02', ids)

    def test_retry_replays_one_receipt_without_new_samples(self):
        first = self.invoke(REVIEW_ACTION, self.review_data())
        counts_after_first = self.counts()
        second = self.invoke(REVIEW_ACTION, self.review_data())
        self.assertTrue(second['reused'])
        self.assertEqual(second['selected'], first['selected'])
        self.assertEqual(second['alternative_loss'], first['alternative_loss'])
        self.assertEqual(self.counts(), counts_after_first)
        self.assertEqual(self.counts()['reviews'], 1)
        # The morning outcomes are untouched by the review.
        self.assertEqual(self.counts()['outcomes'], 12)
        read = self.invoke('read-large-group-review', {'review_id': 'review-third-batch-12'})
        self.assertEqual(read['selected'], 'bamboo-stop')
        self.assertFalse(read['reused'])

    def test_parallel_reviews_create_exactly_one_receipt(self):
        data = self.review_data('review-parallel')
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self.app.dispatch(REVIEW_ACTION, dict(data)), range(10)))
        bodies = [body for body, _ in results]
        self.assertEqual(sum(not body['reused'] for body in bodies), 1)
        self.assertTrue(all(body['selected'] == 'bamboo-stop' for body in bodies))
        self.assertEqual(self.counts()['reviews'], 1)

    def test_same_review_id_changed_input_is_conflict(self):
        self.invoke(REVIEW_ACTION, self.review_data())
        with self.assertRaises(ServiceError) as raised:
            self.invoke(REVIEW_ACTION, self.review_data(party_size=10))
        self.assertEqual(raised.exception.status, 409)
        self.assertEqual(raised.exception.code, 'large_group_review_conflict')
        self.assertEqual(self.counts()['reviews'], 1)

    def test_unknown_ref_is_reported_or_strictly_rejected(self):
        data = self.review_data('review-bad-ref', observation_refs=['morning-basket-small-01', 'ghost-number'])
        result = self.invoke(REVIEW_ACTION, data)
        self.assertEqual(result['resolved_refs'], 1)
        self.assertEqual(result['missing_refs'], ['ghost-number'])
        strict = self.review_data('review-strict-ref', strict_refs=True,
                                  observation_refs=['ghost-number'])
        with self.assertRaises(ServiceError) as raised:
            self.invoke(REVIEW_ACTION, strict)
        self.assertEqual(raised.exception.code, 'unknown_observation_ref')

    def test_tier_evidence_can_keep_the_standing_route(self):
        # Three fresh twelve-person basket successes outweigh bamboo 1/1.
        with self.app.storage.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            for i in range(3):
                rid = f'extra-basket-large-ok-{i}'
                db.execute(
                    '''INSERT INTO dispatch_receipt(receipt,scope,segment,epoch,at,item,
                           request_hash,result,party_size,party_tier)
                       VALUES(?,?,?,?,?,?,?,?,?,?)''',
                    (rid, self.scope, 'lane-2', 1, 118 + i, 'basket-stop', 'h', '{}', 12, 'twelve'))
                db.execute(
                    '''INSERT INTO outcome(event,receipt,label,at,received) VALUES(?,?,?,?,?)''',
                    (f'ev-extra-basket-ok-{i}', rid, strategy.LABELS[0], 119 + i, 120 + i))
            db.commit()
        refs = [f'extra-basket-large-ok-{i}' for i in range(3)] + self.bamboo_large_refs
        result = self.invoke(REVIEW_ACTION,
                             self.review_data('review-keep-basket', observation_refs=refs))
        self.assertEqual(result['decision'], large_group.KEEP_ORIGINAL)
        self.assertEqual(result['selected'], 'basket-stop')
        self.assertTrue(result['kept_original'])
        self.assertEqual(result['alternative_loss']['key'], 'bamboo-stop')
        basket = next(r for r in result['routes'] if r['key'] == 'basket-stop')
        self.assertAlmostEqual(basket['tier_evidence']['rate'], 5 / 7, places=4)

    def test_no_viable_route_raises_without_persisting(self):
        for key in ('basket-stop', 'bamboo-stop'):
            self.invoke('bind-demo-host', {'scope': self.scope, 'key': key,
                                           'expected_generation': 1, 'enabled': False, 'at': 135})
        with self.assertRaises(ServiceError) as raised:
            self.invoke(REVIEW_ACTION, self.review_data('review-dead-end'))
        self.assertEqual(raised.exception.status, 409)
        self.assertEqual(raised.exception.code, 'no_viable_large_group_route')
        self.assertEqual(self.counts()['reviews'], 0)

    def test_read_unknown_review_is_404(self):
        with self.assertRaises(ServiceError) as raised:
            self.invoke('read-large-group-review', {'review_id': 'never-reviewed'})
        self.assertEqual(raised.exception.status, 404)
        self.assertEqual(raised.exception.code, 'large_group_review_not_found')

    def test_action_and_field_aliases_are_accepted(self):
        data = {
            'run': 'alias-review-1', 'scope': self.scope, 'at': 140, 'group_size': 12,
            'tier': 'large-12', 'original': 'basket-stop', 'alternative': 'bamboo-stop',
            'lane': 'lane-2', 'accessible': True, 'slot': 52200, 'minutes_left': 90,
            'connection_at': 53100, 'late_minutes': 8, 'refs': self.refs,
        }
        result = self.app.dispatch('large-group-route-review', data)[0]
        self.assertEqual(result['selected'], 'bamboo-stop')
        read = self.app.dispatch('read-large-group-route-review', {'id': 'alias-review-1'})[0]
        self.assertEqual(read['selected'], 'bamboo-stop')
        self.assertIn(REVIEW_ACTION, self.app.actions)
        self.assertIn('review-large-group-routes', self.app.actions)
        self.assertIn(SUMMARY_ACTION, self.app.actions)

    def test_summary_of_200_records_returns_within_one_second(self):
        bulk_scope = 'bulk-street'
        receipts, outcomes = [], []
        for index in range(200):
            receipt = f'bulk-obs-{index:04d}'
            item = 'basket-stop' if index % 2 == 0 else 'bamboo-stop'
            size = 12 if index % 3 == 0 else 4
            tier = strategy.tier_for_size(size)
            receipts.append((receipt, bulk_scope, 'lane-2', 1, 200 + index, item,
                              'hash', json.dumps({'n': index}), size, tier))
            outcomes.append((f'bulk-event-{index:04d}', receipt,
                             strategy.LABELS[index % 2], 201 + index, 202 + index))
        with self.app.storage.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            db.executemany(
                '''INSERT INTO dispatch_receipt(receipt,scope,segment,epoch,at,item,
                       request_hash,result,party_size,party_tier)
                   VALUES(?,?,?,?,?,?,?,?,?,?)''', receipts)
            db.executemany(
                'INSERT INTO outcome(event,receipt,label,at,received) VALUES(?,?,?,?,?)', outcomes)
            db.commit()
        started = time.perf_counter()
        summary = self.invoke(SUMMARY_ACTION, {'scope': bulk_scope, 'epoch': 1, 'limit': 200})
        elapsed = time.perf_counter() - started
        self.assertEqual(summary['total'], 200)
        self.assertEqual(summary['returned'], 200)
        self.assertEqual(summary['labeled'], 200)
        self.assertLess(elapsed, 1.0, f'summary took {elapsed:.3f}s')
        routes = {row['route']: row for row in summary['by_route']}
        self.assertEqual(routes['basket-stop']['count'], 100)
        self.assertEqual(routes['bamboo-stop']['count'], 100)
        tiers = {row['tier']: row for row in summary['by_tier']}
        self.assertEqual(tiers['twelve']['count'], 67)  # indices divisible by 3
        self.assertEqual(tiers['small']['count'], 133)


class LargeGroupFixtureTests(unittest.TestCase):
    def test_narrative_fixture_plays(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        app = Application(Path(directory.name) / 'fixture.sqlite3', workflow.configure,
                         workflow.ACTIONS, workflow.REPLAY_ACTIONS)
        steps = load_steps(REVIEW_FIXTURE)
        played = play(app, steps)
        self.assertEqual(played['passed'], len(steps))
        self.assertGreaterEqual(len(steps), 30)

    def test_cli_demo_scenario_retry_and_actions(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        db = Path(directory.name) / 'cli-large.sqlite3'
        demo = subprocess.run(
            [sys.executable, '-m', 'service', '--db', str(db), 'demo',
             '--scenario', str(REVIEW_FIXTURE)],
            check=False, capture_output=True, text=True, cwd=REPO_ROOT)
        self.assertEqual(demo.returncode, 0, demo.stderr)
        played = json.loads(demo.stdout)
        self.assertEqual(played['passed'], 39)

        retry = subprocess.run(
            [sys.executable, '-m', 'service', '--db', str(db), REVIEW_ACTION, '--json',
             json.dumps(next(step for step in load_steps(REVIEW_FIXTURE)
                             if step.action == REVIEW_ACTION and step.data['review_id']
                             == 'review-third-batch-12').data)],
            check=False, capture_output=True, text=True, cwd=REPO_ROOT)
        self.assertEqual(retry.returncode, 0, retry.stderr)
        envelope = json.loads(retry.stdout)
        self.assertTrue(envelope['result']['reused'])
        self.assertEqual(envelope['result']['selected'], 'bamboo-stop')

        actions = subprocess.run([sys.executable, '-m', 'service', 'actions'],
                                 check=True, capture_output=True, text=True, cwd=REPO_ROOT)
        names = json.loads(actions.stdout)['actions']
        for name in (REVIEW_ACTION, 'large-group-route-review', 'read-large-group-review',
                     SUMMARY_ACTION, 'lookup-large-group-observations'):
            self.assertIn(name, names)


class LargeGroupHttpTests(LargeGroupSetup, unittest.TestCase):
    def setUp(self):
        self.start()
        self.api = ApiServer(('127.0.0.1', 0), self.app)
        self.addCleanup(self.api.server_close)
        self.worker = threading.Thread(target=self.api.serve_forever,
                                       kwargs={'poll_interval': 0.02}, daemon=True)
        self.worker.start()
        self.addCleanup(self.worker.join, 2)
        self.addCleanup(self.api.shutdown)

    def request(self, method, path, body=None, headers=None):
        conn = HTTPConnection(*self.api.server_address, timeout=3)
        self.addCleanup(conn.close)
        raw = json.dumps(body).encode('utf-8') if body is not None else b''
        merged = {'Content-Type': 'application/json'}
        merged.update(headers or {})
        conn.request(method, path, raw, merged)
        response = conn.getresponse()
        return response.status, json.loads(response.read())

    def test_http_review_idempotency_and_discovery(self):
        status, body = self.request('GET', '/v1/actions')
        self.assertEqual(status, 200)
        self.assertIn(REVIEW_ACTION, body['actions'])

        payload = self.review_data('http-review-1')
        headers = {'Idempotency-Key': 'lg-http-key-1'}
        status, first = self.request('POST', f'/v1/actions/{REVIEW_ACTION}', payload, headers)
        self.assertEqual(status, 200)
        self.assertFalse(first['replayed'])
        self.assertEqual(first['result']['selected'], 'bamboo-stop')
        self.assertEqual(first['result']['alternative_loss']['key'], 'basket-stop')

        status, replay = self.request('POST', f'/v1/actions/{REVIEW_ACTION}', payload, headers)
        self.assertEqual(status, 200)
        self.assertTrue(replay['replayed'])
        self.assertEqual(replay['result'], first['result'])

        status, conflict = self.request('POST', f'/v1/actions/{REVIEW_ACTION}',
                                        {**payload, 'party_size': 10}, headers)
        self.assertEqual(status, 409)
        self.assertEqual(conflict['error']['code'], 'request_conflict')


if __name__ == '__main__':
    unittest.main()
