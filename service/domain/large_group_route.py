"""Large-group route review under the ``large_group_route`` module name.

The implementation lives in :mod:`service.domain.large_group`; this shim
re-exports its public surface so callers/tests can import either name.
"""
from .large_group import *  # noqa: F401,F403
from . import large_group as _core

configure = _core.configure
review = _core.review
issue = _core.review
issue_review = _core.issue_review
run_review = _core.run_review
review_route = _core.review_route
review_large_group = _core.review_large_group
read_review = _core.read_review
get_review = _core.get_review
read_route_review = _core.read_route_review
list_reviews = _core.list_reviews
list_review_records = _core.list_review_records
summarize = _core.summarize
summary = _core.summary
summarize_observations = _core.summarize_observations
lookup = _core.lookup
parse_request = _core.parse_request
normalize_tier = _core.normalize_tier
tier_for_size = _core.strategy.tier_for_size
resolve_observations = _core.resolve_observations
aggregate = _core.aggregate
choose_continuation = _core.choose_continuation
evaluate_routes = _core.evaluate_routes
REVIEW_TABLE = _core.REVIEW_TABLE
KEEP_ORIGINAL = _core.KEEP_ORIGINAL
SWITCH_ALTERNATIVE = _core.SWITCH_ALTERNATIVE
