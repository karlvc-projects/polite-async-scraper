"""A site adapter only knows how to read ONE site. Everything else is shared.

To add a new source, subclass SiteAdapter and implement two parse methods.
Throttling, retries, robots.txt, resume, dedupe and alerts come from the framework.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass
class ListingPage:
    detail_urls: list[str]
    next_url: str | None


class SiteAdapter(ABC):
    name: str
    start_urls: list[str]
    required_fields: tuple[str, ...] = ()

    @abstractmethod
    def parse_listing(self, html: str, url: str) -> ListingPage: ...

    @abstractmethod
    def parse_detail(self, html: str, url: str) -> dict: ...

    def record_key(self, record: dict) -> str:
        """Natural key used for dedupe and change detection. Defaults to the source URL."""
        return record["source_url"]
