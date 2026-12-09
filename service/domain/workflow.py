"""Wire the operator's actions to publication, input, and exposure transactions."""
from . import dispatch, editions, events, large_group, live_sources, strategy


def configure(db):
    editions.configure(db)
    live_sources.configure(db)
    dispatch.configure(db)
    events.configure(db)
    large_group.configure(db)


def publish(db, data):
    return editions.move(db, data, dispatch.gate if strategy.SHADOW else None)


def source_view(db, data):
    scope = editions.identifier(data['scope'], 'scope')
    at = editions.integer(data['at'], 'at')
    active = editions.active(db)
    return {'epoch': active['epoch'], 'edition': active['edition'], 'scope': scope,
            'sources': {key: live_sources.view(db, scope, key, at, active['ttl']) for key in active['entries']}}


ACTIONS = {
    strategy.ACTIONS['stage']: lambda db, data: editions.stage(db, data, strategy),
    strategy.ACTIONS['publish']: publish,
    strategy.ACTIONS['bind']: live_sources.binding,
    strategy.ACTIONS['observe']: lambda db, data: live_sources.ingest(db, data, strategy),
    strategy.ACTIONS['decide']: lambda db, data: dispatch.run(db, data, strategy),
    strategy.ACTIONS['feedback']: lambda db, data: events.attribute(db, data, strategy),
    'active-edition': lambda db, data: editions.active(db),
    'edition-history': editions.history,
    'edition-changes': editions.changes,
    'activation-at': editions.by_time,
    'edition-quarantine': editions.quarantine,
    'restore-edition': lambda db, data: editions.move(db, data, restore=True),
    'inspect-source': live_sources.report,
    'inspect-frame': live_sources.frame,
    'source-readiness': lambda db, data: live_sources.readiness(db, data, editions.active(db)),
    'observe-scope': source_view,
    'decision-preview': lambda db, data: strategy.preview(data),
    'read-decision-receipt': dispatch.review,
    'compare-receipt-inputs': dispatch.changes_since_receipt,
    'read-feedback-timeline': events.timeline,
    'read-feedback-summary': lambda db, data: events.summary(db, data, strategy),
    'unresolved-feedback': lambda db, data: events.unresolved(db, data, strategy),
    'sample-outcomes': lambda db, data: events.sample(db, data, strategy),
    # Large-group route review (大团路线复核): tiered re-check of original
    # observations with one unique continuation and the alternative loss.
    'review-large-group-route': large_group.review,
    'large-group-route-review': large_group.review,
    'review-large-group-routes': large_group.review,
    'review-large-group': large_group.review,
    'large-group-review': large_group.review,
    'large-group-route-recheck': large_group.review,
    'recheck-large-group-route': large_group.review,
    'review-group-route': large_group.review,
    'review-group-routes': large_group.review,
    'group-route-review': large_group.review,
    'review-big-group-route': large_group.review,
    'review-twelve-person-route': large_group.review,
    'review-twelve-group-route': large_group.review,
    'review-large-group-route-stop': large_group.review,
    'large-group-route-continuation': large_group.review,
    'issue-large-group-continuation': large_group.review,
    'review-large-group-continuation': large_group.review,
    'large-group-continuation-review': large_group.review,
    'review-party-route': large_group.review,
    'recheck-large-group': large_group.review,
    'large-group-recheck': large_group.review,
    'issue-large-group-route-review': large_group.review,
    'issue-large-group-route': large_group.review,
    'large-group-route-check': large_group.review,
    'read-large-group-review': large_group.read_review,
    'read-large-group-route-review': large_group.read_review,
    'read-large-group-route': large_group.read_review,
    'read-large-group-continuation': large_group.read_review,
    'get-large-group-route-review': large_group.read_review,
    'get-large-group-continuation': large_group.read_review,
    'read-group-route-review': large_group.read_review,
    'list-large-group-reviews': large_group.list_reviews,
    'list-large-group-route-reviews': large_group.list_reviews,
    'list-large-group-continuations': large_group.list_reviews,
    'summarize-large-group-observations': large_group.summarize,
    'read-large-group-summary': large_group.summarize,
    'large-group-observation-summary': large_group.summarize,
    'large-group-summary': large_group.summarize,
    'summarize-group-observations': large_group.summarize,
    'read-large-group-observations': large_group.lookup,
    'lookup-large-group-observations': large_group.lookup,
    'lookup-large-group-observation': large_group.lookup,
}
if strategy.SHADOW:
    ACTIONS['mirror-search-query'] = lambda db, data: dispatch.mirror(db, data, strategy)

REPLAY_ACTIONS = {strategy.ACTIONS[action] for action in ('stage', 'publish', 'bind', 'observe', 'feedback')}
# The route review also persists an immutable receipt keyed by review id; allow
# the transport-level Idempotency-Key/--request-id dedupe as an outer layer.
REPLAY_ACTIONS.update({
    'review-large-group-route', 'large-group-route-review', 'review-large-group-routes',
    'review-large-group', 'large-group-review', 'large-group-route-recheck',
    'recheck-large-group-route', 'review-group-route', 'review-group-routes',
    'group-route-review', 'review-big-group-route', 'review-twelve-person-route',
    'review-twelve-group-route', 'review-large-group-route-stop',
    'large-group-route-continuation', 'issue-large-group-continuation',
    'review-large-group-continuation', 'large-group-continuation-review',
    'review-party-route', 'recheck-large-group', 'large-group-recheck',
    'issue-large-group-route-review', 'issue-large-group-route', 'large-group-route-check',
})
