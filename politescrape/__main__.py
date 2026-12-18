"""Run an adapter from the command line.

    python -m politescrape books --max-pages 2
    python -m politescrape books --refresh          # refetch to catch amended records

Exit code 0 = ok, 2 = finished with problems (layout change, failures) worth alerting on.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

import httpx

from politescrape.adapters.books_toscrape import BooksToScrape
from politescrape.fetcher import HostPolicy, PoliteFetcher
from politescrape.runner import JsonlSink, crawl
from politescrape.store import Store

ADAPTERS = {"books": BooksToScrape}


async def run(args) -> int:
    adapter = ADAPTERS[args.site]()
    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
        fetcher = PoliteFetcher(
            client,
            user_agent=args.user_agent,
            default_policy=HostPolicy(min_interval=args.min_interval, max_concurrency=args.concurrency),
        )
        stats = await crawl(
            adapter,
            fetcher,
            Store(args.db),
            JsonlSink(args.out),
            max_pages=args.max_pages,
            refresh=args.refresh,
        )
    print(
        f"{adapter.name}: {stats.listing_pages} listing pages, {stats.fetched} fetched, "
        f"{stats.resumed_skips} resumed-skips, new={stats.new} changed={stats.changed} "
        f"unchanged={stats.unchanged} | http: {fetcher.stats}"
    )
    for problem in stats.problems:
        print(f"PROBLEM: {problem}", file=sys.stderr)
    return 0 if stats.ok else 2


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="politescrape")
    p.add_argument("site", choices=sorted(ADAPTERS))
    p.add_argument("--out", default="data/records.jsonl")
    p.add_argument("--db", default="data/state.sqlite")
    p.add_argument("--max-pages", type=int)
    p.add_argument("--refresh", action="store_true")
    p.add_argument("--min-interval", type=float, default=1.0, help="seconds between requests per host")
    p.add_argument("--concurrency", type=int, default=2, help="parallel requests per host")
    p.add_argument("--user-agent", default="politescrape-demo/0.1 (+https://github.com/karlvc-projects)")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
