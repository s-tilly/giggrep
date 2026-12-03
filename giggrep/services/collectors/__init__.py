"""Collector registry package — imports built-in collectors to auto-register them."""

from giggrep.services.collectors import (  # noqa: F401
    baiser_sale,
    html_llm,
    olympia,
    opendata_paris,
    paris_jazz_club,
    rss,
    sunset_sunside,
    ticketmaster,
    zenith_paris,
)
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
