import asyncio
import json
from datetime import datetime, timezone

import httpx
import pytest

from politescrape.adapters.books_toscrape import BooksToScrape
from politescrape.fetcher import GaveUp, HostPolicy, RobotsDisallowed, parse_retry_after
from politescrape.runner import JsonlSink, crawl
from politescrape.store import Store
from tests.conftest import BASE, book_html


def run(make_fetcher, store, sink, **kw):
    fetcher = kw.pop("fetcher", None) or make_fetcher()
    return asyncio.run(crawl(BooksToScrape(), fetcher, store, sink, **kw)), fetcher


def records(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_full_crawl_respects_robots(make_fetcher, tmp_path):
    out = tmp_path / "out.jsonl"
    stats, fetcher = run(make_fetcher, Store(), JsonlSink(out))
    assert stats.ok, stats.problems
    assert stats.listing_pages == 2
    assert stats.new == 4 and stats.robots_skipped == 1  # private/book-c is disallowed
    rows = records(out)
    assert {r["upc"] for r in rows} == {"UPC-a", "UPC-b", "UPC-d", "UPC-e"}
    assert rows[0]["price"] in (10.0, 12.5) and rows[0]["in_stock"] == 5 and rows[0]["rating"] == 3


def test_429_honours_retry_after_and_slows_that_host(site, make_fetcher, fake_time):
    path = "/catalogue/book-a/index.html"
    site.scripted[path] = [httpx.Response(429, headers={"Retry-After": "7"})]
    fetcher = make_fetcher(HostPolicy(min_interval=1.0, max_retries=3))
    resp = asyncio.run(fetcher.get(BASE + path))
    assert resp.status_code == 200
    assert 7.0 in fake_time.sleeps
    assert fetcher.stats["throttled"] == 1
    assert fetcher._hosts["books.toscrape.com"].policy.min_interval == pytest.approx(1.5)


def test_503_without_retry_after_uses_bounded_jittered_backoff(site, make_fetcher, fake_time):
    path = "/catalogue/book-a/index.html"
    site.scripted[path] = [httpx.Response(503), httpx.Response(503)]
    asyncio.run(make_fetcher(HostPolicy(min_interval=0, base_backoff=2.0, max_retries=3)).get(BASE + path))
    first, second = fake_time.sleeps
    assert 0 <= first <= 2.0 and 0 <= second <= 4.0  # full jitter within 2*2^attempt


def test_gives_up_and_reports(site, make_fetcher, tmp_path):
    path = "/catalogue/book-b/index.html"
    site.scripted[path] = [httpx.Response(500)] * 10
    stats, _ = run(make_fetcher, Store(), JsonlSink(tmp_path / "o.jsonl"))
    assert stats.failed == [BASE + path]
    assert not stats.ok and any("failed after retries" in p for p in stats.problems)
    assert site.hits[path] == 4  # 1 try + 3 retries


def test_gaveup_exception(site, make_fetcher):
    site.scripted["/x"] = [httpx.Response(503)] * 10
    with pytest.raises(GaveUp, match="after 4 attempts"):
        asyncio.run(make_fetcher().get(BASE + "/x"))


def test_robots_disallowed_raises(make_fetcher):
    with pytest.raises(RobotsDisallowed):
        asyncio.run(make_fetcher().get(BASE + "/catalogue/private/book-c/index.html"))


def test_interrupted_backfill_resumes_without_refetching(site, make_fetcher, tmp_path):
    db, out = tmp_path / "state.sqlite", tmp_path / "o.jsonl"
    first, _ = run(make_fetcher, Store(db), JsonlSink(out), max_pages=1)  # "interrupted" after page 1
    assert first.new == 2

    second, _ = run(make_fetcher, Store(db), JsonlSink(out))
    assert second.resumed_skips == 3  # a, b and the robots-skipped c
    assert second.new == 2  # only d and e are fetched
    assert site.hits["/catalogue/book-a/index.html"] == 1


def test_refresh_detects_unchanged_and_amended_records(site, make_fetcher, tmp_path):
    db, out = tmp_path / "state.sqlite", tmp_path / "o.jsonl"
    run(make_fetcher, Store(db), JsonlSink(out))

    site.pages["/catalogue/book-d/index.html"] = book_html("Book D", "UPC-d", "45.00")  # price amended
    stats, _ = run(make_fetcher, Store(db), JsonlSink(out), refresh=True)
    assert stats.changed == 1 and stats.unchanged == 3
    assert records(out)[-1]["upc"] == "UPC-d" and records(out)[-1]["change"] == "changed"


def test_layout_change_is_flagged(site, make_fetcher, tmp_path):
    for slug in "abde":
        site.pages[f"/catalogue/book-{slug}/index.html"] = book_html(f"Book {slug}", f"UPC-{slug}", None)
    stats, _ = run(make_fetcher, Store(), JsonlSink(tmp_path / "o.jsonl"))
    assert not stats.ok
    assert any("'price' empty on 4/4 records" in p for p in stats.problems)


def test_min_interval_spaces_requests_per_host(make_fetcher, fake_time):
    fetcher = make_fetcher(HostPolicy(min_interval=2.0, max_concurrency=1))

    async def three():
        for slug in "abd":
            await fetcher.get(f"{BASE}/catalogue/book-{slug}/index.html")

    asyncio.run(three())
    assert fake_time.now == pytest.approx(4.0)  # requests at t=0, 2, 4


def test_parse_retry_after():
    now = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
    assert parse_retry_after("120") == 120
    assert parse_retry_after("Tue, 01 Dec 2026 12:00:30 GMT", now=now) == 30
    assert parse_retry_after("garbage") is None and parse_retry_after(None) is None


@pytest.mark.parametrize("status, allowed", [(404, True), (403, True), (503, False), (429, False)])
def test_robots_status_handling_follows_rfc_9309(site, make_fetcher, status, allowed):
    site.scripted["/robots.txt"] = [httpx.Response(status)]
    fetcher = make_fetcher()
    url = BASE + "/catalogue/book-a/index.html"
    if allowed:
        assert asyncio.run(fetcher.get(url)).status_code == 200
    else:
        with pytest.raises(RobotsDisallowed):
            asyncio.run(fetcher.get(url))
