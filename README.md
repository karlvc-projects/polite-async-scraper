# Polite async scraper framework

A shared framework for scraping many sites **without getting blocked and without
starting over**. Each site is a small adapter; throttling, retries, robots.txt, resume,
dedupe and layout-change alerts are handled once, for all of them.

> Portfolio demo by Vishul Chauhan. The example adapter targets
> [books.toscrape.com](https://books.toscrape.com), a sandbox site made for scraping practice.

```mermaid
flowchart LR
    L[Listing pages] --> A[Site adapter<br/>parse_listing / parse_detail]
    A --> F[PoliteFetcher<br/>robots.txt · per-host limits<br/>Retry-After · backoff]
    F --> S[(SQLite checkpoint<br/>done URLs · content hashes)]
    S --> O[records.jsonl<br/>new / changed only]
    A --> Q[Layout monitor<br/>empty required fields → alert]
```

## What it handles

| Situation | Behaviour |
|---|---|
| `429 Too Many Requests` | Honours `Retry-After` (seconds or HTTP date), then slows **that host** by 1.5× for the rest of the run |
| `503` / timeouts | Exponential backoff with full jitter, capped; other hosts keep going |
| robots.txt | Read once per host and obeyed; status codes handled per RFC 9309 |
| Backfill interrupted | Rerun continues from where it stopped; finished URLs aren't refetched |
| Record amended at source | `--refresh` refetches and flags it `changed`; identical content is `unchanged` |
| Site changes its HTML | Parsers return empty fields → run exits `2` with *"'price' empty on 4/4 records"* |

## Run

```bash
pip install -e ".[dev]"
python -m politescrape books --max-pages 2      # 1 req/s, 2 parallel per host
python -m politescrape books                    # resumes, fetches only what's left
python -m politescrape books --refresh          # catch amended records
pytest -q                                       # offline: fake site via httpx.MockTransport
```

## Add a site

```python
class CourtDecisions(SiteAdapter):
    name = "court_x"
    start_urls = ["https://example-court.gov/decisions?page=1"]
    required_fields = ("citation", "decision_date", "title")

    def parse_listing(self, html, url) -> ListingPage: ...
    def parse_detail(self, html, url) -> dict: ...
    def record_key(self, record):
        return record["citation"]  # dedupe key
```

## Tests cover

429 + Retry-After · 503 backoff bounds · giving up after N retries · robots.txt rules and
RFC 9309 status handling · per-host request spacing · resume after interruption ·
amended-record detection · layout-change alert.

**Stack:** Python asyncio · httpx · BeautifulSoup · SQLite · pytest · GitHub Actions
