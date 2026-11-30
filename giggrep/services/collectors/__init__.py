"""Collector registry package — imports built-in collectors to auto-register them."""

from giggrep.services.collectors import html_llm, opendata_paris, rss, ticketmaster  # noqa: F401
from giggrep.services.collectors.base import (
    COLLECTORS,
    BaseCollector,
    CandidateEvent,
    CollectionResult,
    get_collector,
    get_registered_source_types,
    register_collector,
)

__all__ = [
    "BaseCollector",
    "COLLECTORS",
    "CandidateEvent",
    "CollectionResult",
    "get_collector",
    "get_registered_source_types",
    "register_collector",
]
