"""An in-memory fake of books.toscrape.com, served through httpx.MockTransport (no network)."""

from __future__ import annotations

import random
from collections import defaultdict

import httpx
import pytest

from politescrape.fetcher import HostPolicy, PoliteFetcher

BASE = "https://books.toscrape.com"


def book_html(title: str, upc: str, price: str | None, stock: int = 5) -> str:
    price_html = f'<p class="price_color">£{price}</p>' if price is not None else ""
    return f"""<html><body><div class="product_main">
      <h1>{title}</h1>{price_html}
      <p class="instock availability">In stock ({stock} available)</p>
      <p class="star-rating Three"></p></div>
      <table class="table table-striped"><tr><th>UPC</th><td>{upc}</td></tr></table>
    </body></html>"""


def listing_html(links: list[str], next_href: str | None) -> str:
    items = "".join(f'<article class="product_pod"><h3><a href="{h}">x</a></h3></article>' for h in links)
    nxt = f'<li class="next"><a href="{next_href}">next</a></li>' if next_href else ""
    return f"<html><body>{items}<ul>{nxt}</ul></body></html>"


class FakeSite:
    def __init__(self):
        self.pages = {
            "/robots.txt": "User-agent: *\nDisallow: /catalogue/private/",
            "/catalogue/page-1.html": listing_html(
                ["book-a/index.html", "book-b/index.html", "private/book-c/index.html"], "page-2.html"
            ),
            "/catalogue/page-2.html": listing_html(["book-d/index.html", "book-e/index.html"], None),
        }
        for slug, price in [("a", "10.00"), ("b", "12.50"), ("c", "9.99"), ("d", "51.77"), ("e", "3.20")]:
            path = f"/catalogue/{'private/' if slug == 'c' else ''}book-{slug}/index.html"
            self.pages[path] = book_html(f"Book {slug.upper()}", f"UPC-{slug}", price)
        self.scripted: dict[str, list[httpx.Response]] = defaultdict(list)  # path -> responses to serve first
        self.hits: dict[str, int] = defaultdict(int)

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.hits[path] += 1
        if self.scripted[path]:
            return self.scripted[path].pop(0)
        if path in self.pages:
            return httpx.Response(200, text=self.pages[path])
        return httpx.Response(404, text="not found")


class FakeTime:
    """Deterministic clock: sleeping advances time instantly."""

    def __init__(self):
        self.now = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(round(seconds, 3))
        self.now += seconds


@pytest.fixture
def site():
    return FakeSite()


@pytest.fixture
def fake_time():
    return FakeTime()


@pytest.fixture
def make_fetcher(site, fake_time):
    clients = []

    def _make(policy: HostPolicy | None = None, **kwargs) -> PoliteFetcher:
        client = httpx.AsyncClient(transport=httpx.MockTransport(site.handler))
        clients.append(client)
        return PoliteFetcher(
            client,
            default_policy=policy or HostPolicy(min_interval=0.0, max_retries=3, base_backoff=1.0),
            sleep=fake_time.sleep,
            clock=fake_time.clock,
            rng=random.Random(0),
            **kwargs,
        )

    yield _make
