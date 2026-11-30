"""Base contract and registry for GigGrep concert collectors."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import ClassVar, Literal

from giggrep.models import Artist, Source
from giggrep.services.llm import TokenUsage


@dataclass
class CandidateEvent:
    title: str
    artist_text: str
    venue: str
    date_iso: str
    time_str: str = ""
    event_url: str = ""
    category: str = "autre_musique"
    matched_artist_ids: list[int] = field(default_factory=list)


@dataclass
class CollectionResult:
    status: Literal["ok", "unchanged", "skipped"]
    events: list[CandidateEvent] = field(default_factory=list)
    total_items_found: int = 0
    content_hash: str = ""
    valid_urls: set[str] | None = None
    fallback_url: str = ""
    warnings: list[str] = field(default_factory=list)
    usage: TokenUsage = field(default_factory=TokenUsage)
    message: str = ""


class BaseCollector(ABC):
    """Abstract interface implemented by every GigGrep source collector."""

    source_type: ClassVar[str]
    watchdog_drop_check: ClassVar[bool] = True

    @abstractmethod
    def collect(
        self,
        source: Source,
        active_artists: Sequence[Artist],
        *,
        force: bool = False,
    ) -> CollectionResult:
        """Collect candidate events for the given source."""


COLLECTORS: dict[str, type[BaseCollector]] = {}


def register_collector(collector_cls: type[BaseCollector]) -> type[BaseCollector]:
    """Register a collector class by its source_type key."""
    key = getattr(collector_cls, "source_type", "").strip()
    if not key:
        raise ValueError(f"{collector_cls.__name__} doit définir un attribut source_type non vide.")
    COLLECTORS[key] = collector_cls
    return collector_cls


def get_collector(source_type: str) -> BaseCollector:
    """Instantiate the registered collector for a given source_type."""
    collector_cls = COLLECTORS.get(source_type)
    if collector_cls is None:
        raise KeyError(f"Aucun collecteur enregistré pour source_type='{source_type}'.")
    return collector_cls()


def get_registered_source_types() -> set[str]:
    """Return the set of all registered collector keys."""
    return set(COLLECTORS.keys())
