"""Fetch URL content with caching and rate limiting.

Twitter/X URLs (including t.co short links) are routed through a Playwright
browser session which executes JavaScript and mimics human behaviour.
All other URLs are fetched with plain httpx.
"""

import asyncio
from datetime import datetime
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from src.fetcher.cache import URLCache
from src.models import FetchedContent

_TWITTER_DOMAINS = {"twitter.com", "x.com"}

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


class ContentFetcher:
    def __init__(self, cache: URLCache, rate_limit_delay: float = 1.0):
        self._cache = cache
        self._delay = rate_limit_delay
        self._twitter: "TwitterFetcher | None" = None

    async def start_twitter(self) -> None:
        """Launch the Playwright browser for Twitter fetching."""
        from src.fetcher.twitter import TwitterFetcher
        self._twitter = TwitterFetcher()
        await self._twitter.start()

    async def close_twitter(self) -> None:
        if self._twitter:
            await self._twitter.close()
            self._twitter = None

    async def fetch(self, url: str) -> FetchedContent:
        cached = self._cache.get(url)
        if cached is not None and _is_good_cache(cached):
            return cached

        content = await self._fetch_remote(url)
        # Only cache successful fetches — failures will be retried on next run
        if content.text and len(content.text) > 5:
            self._cache.set(content)
            # If the URL was a t.co short link that resolved to a different URL,
            # also cache under the original t.co URL so future lookups hit the cache.
            if content.url != url:
                self._cache.set(FetchedContent(
                    url=url,
                    title=content.title,
                    text=content.text,
                    status_code=content.status_code,
                    error=content.error,
                    fetched_at=content.fetched_at,
                ))
        return content

    async def fetch_many(self, urls: list[str]) -> list[FetchedContent]:
        results = []
        for url in urls:
            results.append(await self.fetch(url))
        return results

    async def _fetch_remote(self, url: str) -> FetchedContent:
        # Resolve t.co short links first
        resolved = url
        is_twitter = _domain(url) in _TWITTER_DOMAINS
        if _domain(url) == "t.co":
            resolved = await _resolve_redirect(url) or url
            is_twitter = True  # t.co always resolves to Twitter/X

        if is_twitter or _domain(resolved) in _TWITTER_DOMAINS:
            if self._twitter is None:
                await self.start_twitter()
            return await self._twitter.fetch(resolved)

        await asyncio.sleep(self._delay)
        return await _fetch_plain(resolved)


async def _fetch_plain(url: str) -> FetchedContent:
    try:
        async with httpx.AsyncClient(
            headers=_HEADERS, follow_redirects=True, timeout=15.0
        ) as client:
            response = await client.get(url)
            title, text = (
                _extract_text(response.text)
                if response.status_code == 200
                else (None, None)
            )
            return FetchedContent(
                url=url, title=title, text=text,
                status_code=response.status_code,
                fetched_at=datetime.now(),
            )
    except Exception as exc:
        return FetchedContent(
            url=url, title=None, text=None,
            status_code=0, error=str(exc),
            fetched_at=datetime.now(),
        )


async def _resolve_redirect(url: str) -> str | None:
    try:
        async with httpx.AsyncClient(
            headers=_HEADERS, follow_redirects=True, timeout=10.0
        ) as client:
            response = await client.head(url)
            return str(response.url)
    except Exception:
        return None


def _extract_text(html: str) -> tuple[str | None, str | None]:
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "nav", "footer", "header", "aside"]):
        tag.decompose()
    title = soup.title.string.strip() if soup.title and soup.title.string else None
    body = soup.find("article") or soup.find("main") or soup.body
    text = body.get_text(separator=" ", strip=True) if body else None
    if text and len(text) > 8000:
        text = text[:8000] + "…"
    return title, text


def _is_good_cache(cached: FetchedContent) -> bool:
    """Return True only if cached content is genuinely useful."""
    if not cached.text:
        return False
    if len(cached.text) < 5:
        return False
    if "JavaScript is not available" in cached.text:
        return False
    return True


def _domain(url: str) -> str:
    try:
        return urlparse(url).netloc.lower().removeprefix("www.")
    except Exception:
        return ""
