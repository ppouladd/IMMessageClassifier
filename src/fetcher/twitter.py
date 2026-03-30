"""Playwright-based Twitter/X fetcher with human-like behaviour.

Launches a headless Chromium browser that executes JavaScript, mimics a real
user session, and extracts tweet text. The browser is reused across all fetches
in a run — call start() once, fetch() many times, close() at the end.

Human-like measures to avoid bot detection:
  - Random viewport sizes and user agents
  - Random delays between and within page loads
  - Mouse movement and scroll before extracting
  - Disables navigator.webdriver flag
  - Randomised timing so requests don't arrive at fixed intervals
"""

import asyncio
import random
from datetime import datetime

from playwright.async_api import async_playwright

from src.models import FetchedContent

_VIEWPORTS = [
    {"width": 1280, "height": 800},
    {"width": 1440, "height": 900},
    {"width": 1920, "height": 1080},
    {"width": 1366, "height": 768},
]

_USER_AGENTS = [
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_3_1) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 13_6_4) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
]

# Minimum and maximum seconds between Twitter fetches
_DELAY_MIN = 3.0
_DELAY_MAX = 7.0


class TwitterFetcher:
    """Reusable Playwright browser session for fetching Twitter/X content."""

    def __init__(self):
        self._pw = None
        self._browser = None
        self._context = None

    async def start(self) -> None:
        self._pw = await async_playwright().start()
        self._browser = await self._pw.chromium.launch(
            headless=True,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-web-security",
            ],
        )
        self._context = await self._browser.new_context(
            viewport=random.choice(_VIEWPORTS),
            user_agent=random.choice(_USER_AGENTS),
            locale="en-US",
            timezone_id="America/New_York",
            java_script_enabled=True,
        )
        # Mask automation indicators
        await self._context.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
            window.chrome = { runtime: {} };
            Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3] });
            Object.defineProperty(navigator, 'languages', { get: () => ['en-US', 'en'] });
        """)

    async def fetch(self, url: str) -> FetchedContent:
        if not self._browser:
            await self.start()

        page = await self._context.new_page()
        try:
            # Human-like pre-load pause
            await asyncio.sleep(random.uniform(1.0, 2.5))

            await page.goto(url, wait_until="domcontentloaded", timeout=30000)

            # Wait for content to settle
            await asyncio.sleep(random.uniform(2.0, 4.0))

            # Human-like mouse movement and scroll
            await page.mouse.move(
                random.randint(200, 900),
                random.randint(100, 500),
            )
            await asyncio.sleep(random.uniform(0.3, 0.8))
            await page.evaluate(f"window.scrollBy(0, {random.randint(150, 400)})")
            await asyncio.sleep(random.uniform(0.5, 1.5))

            title = await page.title()

            # Try to get tweet text via X's data-testid attribute
            tweet_text = None
            try:
                tweet_el = await page.query_selector('[data-testid="tweetText"]')
                if tweet_el:
                    tweet_text = await tweet_el.inner_text()
            except Exception:
                pass

            # Fall back to full page text if specific selector fails
            if not tweet_text:
                try:
                    tweet_text = await page.inner_text("body")
                    if tweet_text:
                        tweet_text = tweet_text[:4000]
                except Exception:
                    pass

            # Detect login wall — discard if it's just a sign-in prompt
            login_wall = tweet_text and _is_login_wall(tweet_text)
            if login_wall:
                tweet_text = None

            # Inter-request human-like delay
            await asyncio.sleep(random.uniform(_DELAY_MIN, _DELAY_MAX))

            if tweet_text:
                error = None
            elif login_wall:
                error = "Login wall — X requires sign-in to view this tweet"
            elif not tweet_text:
                # Capture a snippet of what we got for debugging
                raw = await page.inner_text("body") if page else ""
                snippet = raw[:200].replace("\n", " ") if raw else "empty page"
                error = f"No content extracted. Page snippet: {snippet}"
            else:
                error = "Unknown failure"

            return FetchedContent(
                url=url,
                title=title,
                text=tweet_text,
                status_code=200 if tweet_text else 0,
                error=error,
                fetched_at=datetime.now(),
            )

        except Exception as exc:
            return FetchedContent(
                url=url, title=None, text=None,
                status_code=0, error=f"{type(exc).__name__}: {exc}",
                fetched_at=datetime.now(),
            )
        finally:
            await page.close()

    async def close(self) -> None:
        if self._context:
            await self._context.close()
        if self._browser:
            await self._browser.close()
        if self._pw:
            await self._pw.stop()


def _is_login_wall(text: str) -> bool:
    """Return True if the page is just an X login prompt with no real content."""
    signals = ["Sign in to X", "Log in to X", "Create account", "Sign in with"]
    hits = sum(1 for s in signals if s in text)
    return hits >= 2 and len(text) < 800
