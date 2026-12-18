"""HTTP fetching that stays inside each site's limits.

* robots.txt is read once per host and honoured (disallowed URLs are skipped, not fetched)
* each host has its own minimum gap between requests and its own concurrency cap
* 429 / 503: honour Retry-After (seconds or HTTP date); otherwise exponential backoff
  with full jitter. Every 429 also slows that host down for the rest of the run.
* other hosts keep running while one host is backing off
"""

from __future__ import annotations

import asyncio
import email.utils
import logging
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

log = logging.getLogger(__name__)

RETRYABLE = {429, 500, 502, 503, 504}


class RobotsDisallowed(Exception):
    """robots.txt does not allow this URL for our user agent."""


class GaveUp(Exception):
    """The URL kept failing after all retries."""

    def __init__(self, url: str, status: int | None, attempts: int):
        super().__init__(f"gave up on {url} after {attempts} attempts (last status {status})")
        self.url, self.status, self.attempts = url, status, attempts


@dataclass
class HostPolicy:
    min_interval: float = 1.0  # seconds between request starts to one host
    max_concurrency: int = 2
    max_retries: int = 5
    base_backoff: float = 2.0
    max_backoff: float = 300.0
    slowdown_on_429: float = 1.5  # min_interval multiplier applied on every 429


@dataclass
class _HostState:
    policy: HostPolicy
    semaphore: asyncio.Semaphore
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    next_slot: float = 0.0
    robots: RobotFileParser | None = None


def parse_retry_after(value: str | None, now: datetime | None = None) -> float | None:
    """Retry-After is either delta-seconds or an HTTP date. Returns seconds, or None."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return max(0.0, (when - now).total_seconds())


class PoliteFetcher:
    def __init__(
        self,
        client: httpx.AsyncClient,
        user_agent: str = "politescrape/0.1 (+contact@example.com)",
        default_policy: HostPolicy | None = None,
        policies: dict[str, HostPolicy] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        rng: random.Random | None = None,
    ):
        self.client = client
        self.user_agent = user_agent
        self.default_policy = default_policy or HostPolicy()
        self.policies = policies or {}
        self._sleep, self._clock = sleep, clock
        self._rng = rng or random.Random()
        self._hosts: dict[str, _HostState] = {}
        self.stats = {"requests": 0, "retries": 0, "throttled": 0, "robots_skipped": 0}

    def _host(self, url: str) -> tuple[str, _HostState]:
        parts = urlsplit(url)
        host = parts.netloc
        if host not in self._hosts:
            # copy: slowing one host down after a 429 must not slow the others
            policy = replace(self.policies.get(host, self.default_policy))
            self._hosts[host] = _HostState(policy, asyncio.Semaphore(policy.max_concurrency))
        return f"{parts.scheme}://{host}", self._hosts[host]

    async def _robots(self, base: str, state: _HostState) -> RobotFileParser:
        async with state.lock:
            if state.robots is None:
                parser = RobotFileParser()
                # RFC 9309: 2xx -> obey the file; 4xx ("unavailable") -> no rules;
                # 5xx, 429 or no answer ("unreachable") -> assume everything is disallowed.
                try:
                    resp = await self.client.get(
                        f"{base}/robots.txt", headers={"User-Agent": self.user_agent}
                    )
                    status = resp.status_code
                except httpx.TransportError:
                    status = None
                if status is not None and 200 <= status < 300:
                    parser.parse(resp.text.splitlines())
                elif status is not None and 400 <= status < 500 and status != 429:
                    parser.parse([])
                else:
                    parser.parse(["User-agent: *", "Disallow: /"])
                state.robots = parser
            return state.robots

    async def _wait_for_slot(self, state: _HostState) -> None:
        async with state.lock:
            now = self._clock()
            start = max(now, state.next_slot)
            state.next_slot = start + state.policy.min_interval
        if start > now:
            await self._sleep(start - now)

    def _backoff(self, policy: HostPolicy, attempt: int) -> float:
        cap = min(policy.max_backoff, policy.base_backoff * (2**attempt))
        return self._rng.uniform(0, cap)  # "full jitter"

    async def get(self, url: str) -> httpx.Response:
        base, state = self._host(url)
        robots = await self._robots(base, state)
        if not robots.can_fetch(self.user_agent, url):
            self.stats["robots_skipped"] += 1
            raise RobotsDisallowed(url)

        policy = state.policy
        status = None
        for attempt in range(policy.max_retries + 1):
            async with state.semaphore:
                await self._wait_for_slot(state)
                self.stats["requests"] += 1
                try:
                    resp = await self.client.get(url, headers={"User-Agent": self.user_agent})
                    status = resp.status_code
                except httpx.TransportError as exc:
                    log.warning("transport error on %s: %s", url, exc)
                    resp, status = None, None

            if resp is not None and status not in RETRYABLE:
                resp.raise_for_status()  # 4xx other than 429 is not worth retrying
                return resp
            if attempt == policy.max_retries:
                break

            self.stats["retries"] += 1
            wait = parse_retry_after(resp.headers.get("Retry-After")) if resp is not None else None
            if status == 429:
                self.stats["throttled"] += 1
                policy.min_interval *= policy.slowdown_on_429
            if wait is None:
                wait = self._backoff(policy, attempt)
            wait = min(wait, policy.max_backoff)
            log.info("%s -> %s; retrying in %.1fs (attempt %d)", url, status, wait, attempt + 1)
            await self._sleep(wait)

        raise GaveUp(url, status, policy.max_retries + 1)
