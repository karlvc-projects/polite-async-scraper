"""Example adapter for books.toscrape.com, a sandbox site built for scraping practice."""

from __future__ import annotations

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from politescrape.adapter import ListingPage, SiteAdapter

_RATING = {"One": 1, "Two": 2, "Three": 3, "Four": 4, "Five": 5}


def _text(node) -> str | None:
    return node.get_text(strip=True) if node else None


class BooksToScrape(SiteAdapter):
    name = "books_toscrape"
    start_urls = ["https://books.toscrape.com/catalogue/page-1.html"]
    required_fields = ("upc", "title", "price")

    def parse_listing(self, html: str, url: str) -> ListingPage:
        soup = BeautifulSoup(html, "html.parser")
        links = [urljoin(url, a["href"]) for a in soup.select("article.product_pod h3 a[href]")]
        nxt = soup.select_one("li.next a[href]")
        return ListingPage(links, urljoin(url, nxt["href"]) if nxt else None)

    def parse_detail(self, html: str, url: str) -> dict:
        soup = BeautifulSoup(html, "html.parser")
        table = {_text(r.th): _text(r.td) for r in soup.select("table.table-striped tr") if r.th}
        price = _text(soup.select_one("div.product_main p.price_color"))
        stock = _text(soup.select_one("div.product_main p.availability")) or ""
        rating = soup.select_one("div.product_main p.star-rating")
        in_stock = re.search(r"\((\d+) available\)", stock)
        return {
            "upc": table.get("UPC"),
            "title": _text(soup.select_one("div.product_main h1")),
            "price": float(re.sub(r"[^\d.]", "", price)) if price else None,
            "currency": "GBP",
            "in_stock": int(in_stock.group(1)) if in_stock else 0,
            "rating": next((v for k, v in _RATING.items() if rating and k in rating.get("class", [])), None),
            "source_url": url,
        }

    def record_key(self, record: dict) -> str:
        return record.get("upc") or record["source_url"]
