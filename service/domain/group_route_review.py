"""Compatibility shim: group route review vocabulary."""
from .large_group_route import *  # noqa: F401,F403
from . import large_group as _core

configure = _core.configure
review_group_route = _core.review
review = _core.review
issue_group_route_review = _core.review
read_group_route_review = _core.read_review
get_group_route_review = _core.read_review
summarize_group_observations = _core.summarize
lookup_group_observations = _core.lookup
