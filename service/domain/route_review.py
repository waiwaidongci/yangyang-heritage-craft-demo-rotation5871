"""Compatibility shim: route review vocabulary."""
from .large_group_route import *  # noqa: F401,F403
from . import large_group as _core

configure = _core.configure
review_route = _core.review
review = _core.review
issue_route_review = _core.review
read_route_review = _core.read_review
get_route_review = _core.read_review
list_route_reviews = _core.list_reviews
summarize_route_observations = _core.summarize
lookup_route_observations = _core.lookup
