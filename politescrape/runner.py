"""Crawl loop: listing pages -> detail pages -> records, with resume and dedupe."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import httpx

from politescrape.adapter import SiteAdapter
from politescrape.fetcher import GaveUp, PoliteFetcher, RobotsDisallowed
from politescrape.quality import LayoutMonitor
from politescrape.store import Store, content_hash

log = logging.getLogger(__name__)


@dataclass
class RunStats:
    listing_pages: int = 0
    fetched: int = 0
    resumed_skips: int = 0
    new: int = 0
    changed: int = 0
    unchanged: int = 0
    robots_skipped: int = 0
    failed: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


class JsonlSink:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, record: dict) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")


async def crawl(
    adapter: SiteAdapter,
    fetcher: PoliteFetcher,
    store: Store,
    sink: JsonlSink,
    max_pages: int | None = None,
    refresh: bool = False,
    monitor: LayoutMonitor | None = None,
) -> RunStats:
    """Crawl `adapter`'s listings. With refresh=False, URLs finished in an earlier run are
    skipped (resume). With refresh=True they are refetched to catch amended content."""
    stats = RunStats()
    monitor = monitor or LayoutMonitor(adapter.required_fields)

    async def process(url: str) -> None:
        if not refresh and store.is_done(url):
            stats.resumed_skips += 1
            return
        try:
            resp = await fetcher.get(url)
        except RobotsDisallowed:
            stats.robots_skipped += 1
            store.mark(url, adapter.name, "skipped")
            return
        except (GaveUp, httpx.HTTPStatusError) as exc:
            log.error("%s", exc)
            stats.failed.append(url)
            store.mark(url, adapter.name, "failed")
            return

        stats.fetched += 1
        record = adapter.parse_detail(resp.text, url)
        record.setdefault("source_url", url)
        monitor.observe(record)

        result = store.upsert_record(adapter.name, adapter.record_key(record), record)
        setattr(stats, result, getattr(stats, result) + 1)
        if result != "unchanged":
            sink.write(
                {
                    **record,
                    "change": result,
                    "collected_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                }
            )
        store.mark(url, adapter.name, "done", content_hash(record))

    for start in adapter.start_urls:
        url: str | None = start
        while url and (max_pages is None or stats.listing_pages < max_pages):
            try:
                resp = await fetcher.get(url)
            except RobotsDisallowed:
                stats.problems.append(f"robots.txt disallows the listing page {url}")
                break
            except (GaveUp, httpx.HTTPStatusError) as exc:
                stats.problems.append(f"listing page failed: {exc}")
                break
            stats.listing_pages += 1
            page = adapter.parse_listing(resp.text, url)
            # per-host limits live in the fetcher, so gathering here is safe
            await asyncio.gather(*(process(u) for u in page.detail_urls))
            url = page.next_url

    if stats.fetched:  # a pure resume run with nothing new has nothing to judge
        stats.problems += monitor.problems()
    if stats.failed:
        stats.problems.append(f"{len(stats.failed)} detail page(s) failed after retries")
    return stats
