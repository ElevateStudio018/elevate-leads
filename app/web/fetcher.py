"""Artig hämtning av webbsidor: robots.txt, låg takt per domän, storleksgräns och ärlig user-agent."""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from ..config import settings

META_CHARSET_RE = re.compile(rb"""<meta[^>]+charset=["']?([a-zA-Z0-9_-]+)""", re.I)


@dataclass
class FetchResult:
    url: str
    final_url: str | None = None
    status: int | None = None
    headers: dict[str, str] = field(default_factory=dict)
    text: str = ""
    elapsed_ms: int | None = None
    error: str | None = None
    ssl_error: bool = False
    robots_blocked: bool = False
    content_type: str = ""
    transient: bool = False

    @property
    def ok(self) -> bool:
        return self.status is not None and 200 <= self.status < 400 and bool(self.text)

    @property
    def host(self) -> str:
        return (urlsplit(self.final_url or self.url).hostname or "").lower()


def decode_body(body: bytes, declared: str | None) -> str:
    encodings: list[str] = []
    if declared:
        encodings.append(declared)
    m = META_CHARSET_RE.search(body[:4096])
    if m:
        encodings.append(m.group(1).decode("ascii", "ignore"))
    encodings += ["utf-8", "cp1252"]
    for enc in encodings:
        try:
            text = body.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
        if text.count("�") < 5:
            return text
    return body.decode("utf-8", errors="replace")


class Fetcher:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self.client = httpx.AsyncClient(
            headers={"User-Agent": settings.user_agent, "Accept-Language": "sv-SE,sv;q=0.9,en;q=0.5",
                     "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5"},
            timeout=httpx.Timeout(settings.http_timeout, connect=10.0),
            follow_redirects=True, max_redirects=6, transport=transport,
            limits=httpx.Limits(max_connections=settings.concurrency * 2, max_keepalive_connections=settings.concurrency),
        )
        self.sem = asyncio.Semaphore(settings.concurrency)
        self._robots: dict[str, RobotFileParser | bool] = {}
        self._robots_locks: dict[str, asyncio.Lock] = {}
        self._host_locks: dict[str, asyncio.Lock] = {}
        self._host_next: dict[str, float] = {}
        self.requests = 0

    async def close(self) -> None:
        await self.client.aclose()

    async def _polite(self, host: str) -> None:
        lock = self._host_locks.setdefault(host, asyncio.Lock())
        async with lock:
            wait = self._host_next.get(host, 0) - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._host_next[host] = time.monotonic() + settings.per_host_delay

    async def robots_allows(self, url: str) -> bool:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        key = f"{parts.scheme}://{host}"
        lock = self._robots_locks.setdefault(key, asyncio.Lock())
        async with lock:
            if key not in self._robots:
                self._robots[key] = await self._load_robots(key)
        rules = self._robots[key]
        if isinstance(rules, bool):
            return rules
        return rules.can_fetch(settings.robots_agent, url)

    async def _load_robots(self, base: str) -> RobotFileParser | bool:
        host = urlsplit(base).hostname or ""
        await self._polite(host)
        try:
            async with self.sem:
                resp = await self.client.get(base + "/robots.txt", timeout=10.0)
            self.requests += 1
        except httpx.HTTPError:
            return True  # webbplatsen nås inte; själva hämtningen får visa felet
        if resp.status_code >= 500:
            return False  # RFC 9309: otillgänglig robots.txt → avstå tills vidare
        if resp.status_code >= 400:
            return True
        parser = RobotFileParser()
        parser.parse(resp.text.splitlines())
        return parser

    async def get(self, url: str, check_robots: bool = True) -> FetchResult:
        result = FetchResult(url=url)
        if check_robots and not await self.robots_allows(url):
            result.robots_blocked = True
            result.error = "robots.txt tillåter inte hämtning"
            return result
        host = (urlsplit(url).hostname or "").lower()
        await self._polite(host)
        start = time.monotonic()
        try:
            async with self.sem:
                async with self.client.stream("GET", url) as resp:
                    self.requests += 1
                    result.status = resp.status_code
                    result.final_url = str(resp.url)
                    result.headers = {k.lower(): v for k, v in resp.headers.items()}
                    result.content_type = result.headers.get("content-type", "")
                    body = b""
                    if not result.content_type or "html" in result.content_type or "text" in result.content_type:
                        chunks: list[bytes] = []
                        size = 0
                        async for chunk in resp.aiter_bytes():
                            chunks.append(chunk)
                            size += len(chunk)
                            if size >= settings.max_bytes:
                                break
                        body = b"".join(chunks)
                    result.text = decode_body(body, resp.charset_encoding)
        except httpx.ConnectError as exc:
            msg = str(exc)
            result.ssl_error = any(s in msg.upper() for s in ("SSL", "CERTIFICATE", "TLS"))
            result.error = f"Anslutningsfel: {msg[:150]}"
            result.transient = not result.ssl_error and "Name or service not known" not in msg \
                and "getaddrinfo failed" not in msg and "nodename nor servname" not in msg
        except httpx.TimeoutException:
            result.error = "Tidsgräns överskreds"
            result.transient = True
        except (httpx.HTTPError, ValueError) as exc:
            result.error = f"{type(exc).__name__}: {str(exc)[:150]}"
        result.elapsed_ms = int((time.monotonic() - start) * 1000)
        # Omdirigering till annan värd: respektera även den värdens robots.txt
        if result.ok and check_robots and result.host and result.host != host:
            if not await self.robots_allows(result.final_url or url):
                return FetchResult(url=url, final_url=result.final_url, robots_blocked=True,
                                   error="robots.txt (efter omdirigering) tillåter inte hämtning")
        return result

    async def get_site(self, domain_or_url: str) -> FetchResult:
        """Hämtar startsidan. Provar https först, sedan http (t.ex. vid certifikatfel)."""
        if domain_or_url.startswith(("http://", "https://")):
            first = domain_or_url
            alt = None if domain_or_url.startswith("http://") else "http://" + domain_or_url.split("://", 1)[1]
        else:
            first = f"https://{domain_or_url}/"
            alt = f"http://{domain_or_url}/"
        res = await self.get(first)
        if res.ok or res.robots_blocked or not alt:
            return res
        if res.error or (res.status or 0) >= 400:
            res2 = await self.get(alt)
            if res2.ok or res2.robots_blocked:
                res2.ssl_error = res.ssl_error
                return res2
            # www-variant
            if not domain_or_url.startswith(("http", "www.")):
                res3 = await self.get(f"https://www.{domain_or_url}/")
                if res3.ok or res3.robots_blocked:
                    return res3
        return res
