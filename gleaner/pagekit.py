"""Shared helpers for browser-based modes: guarded navigation, readable extraction, link discovery."""

from __future__ import annotations

import asyncio
import contextlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import urldefrag, urlparse

from playwright.async_api import Page
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from .core import (SECURITY_CHECK_TEXT_RE, BrowserSession, ChallengeGuard, ChapterNotFound, FetchError,
                   NetworkCapture, safe_content, safe_title)
from .htmlkit import html_to_paragraphs, sanitize_html

READABILITY_SRC = (Path(__file__).parent / "vendor" / "Readability.js").read_text(encoding="utf-8")
READABILITY_JS = "() => {" + READABILITY_SRC + """
  try {
    const doc = document.cloneNode(true);
    const r = new Readability(doc, {charThreshold: 200, keepClasses: false}).parse();
    if (!r) return null;
    return {title: r.title, byline: r.byline, content: r.content, text: r.textContent, excerpt: r.excerpt,
            siteName: r.siteName, published: r.publishedTime, lang: r.lang};
  } catch (e) { return {error: String(e)}; }
}"""

LINKS_JS = """() => {
  const out = [];
  const seen = new Set();
  for (const a of document.querySelectorAll('a[href]')) {
    let href;
    try { href = new URL(a.getAttribute('href'), location.href).href; } catch (e) { continue; }
    if (!/^https?:/.test(href)) continue;
    const text = (a.innerText || a.textContent || a.getAttribute('title') || a.getAttribute('aria-label') || '').trim().replace(/\\s+/g, ' ');
    const key = href + '|' + text;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({href, text: text.slice(0, 200), rel: (a.getAttribute('rel') || '').toLowerCase(),
              cls: ((a.className && a.className.baseVal !== undefined) ? a.className.baseVal : (a.className || '')) + ' ' + (a.id || ''),
              chrome: !!a.closest('header, footer, nav[aria-label*="breadcrumb" i]')});
  }
  return out;
}"""

META_JS = """() => {
  const m = (sel) => { const el = document.querySelector(sel); return el ? (el.getAttribute('content') || el.getAttribute('href') || '') : ''; };
  const h1 = document.querySelector('h1');
  return {
    title: m('meta[property="og:title"]') || (h1 ? h1.innerText.trim() : '') || document.title,
    docTitle: document.title,
    h1: h1 ? h1.innerText.trim() : '',
    image: m('meta[property="og:image"]') || m('meta[name="twitter:image"]'),
    description: m('meta[property="og:description"]') || m('meta[name="description"]'),
    author: m('meta[name="author"]') || m('meta[property="article:author"]') || m('meta[property="book:author"]'),
    siteName: m('meta[property="og:site_name"]'),
    lang: document.documentElement.lang || '',
    rss: Array.from(document.querySelectorAll('link[rel="alternate"][type*="rss"], link[rel="alternate"][type*="atom"]')).map(l => new URL(l.getAttribute('href'), location.href).href),
  };
}"""

SELECTOR_TEXT_JS = """(selectors) => {
  for (const sel of selectors) {
    const el = document.querySelector(sel);
    if (el && el.innerText && el.innerText.trim().length > 300) return [sel, el.innerText, el.innerHTML];
  }
  return null;
}"""

# Content containers used by common novel/serial CMSs (Madara, NovelFull, wuxia themes, WordPress …).
CONTENT_SELECTORS = [
    ".chapter-body", "#chapter-content", ".chapter-content", "#chr-content", ".chr-c", "#chaptercontent",
    ".chapter-c", ".reading-content", ".text-left", "#novel_content", ".chapter-entity", ".epcontent",
    ".cha-words", "#htmlContent", "#booktxt", ".read-content", ".entry-content", "#content", "article",
]

NEXT_TEXT_RE = re.compile(r"^\s*(next(\s+(chapter|page|episode|part))?|下一[章页]|次へ|다음|siguiente|suivant|weiter|"
                          r"next\s*[›»>→]+|[›»→]+|>>)\s*$", re.I)
PREV_TEXT_RE = re.compile(r"^\s*(prev(ious)?(\s+(chapter|page))?|上一[章页]|[‹«←]+|<<)\s*$", re.I)


@dataclass
class Readable:
    title: str
    byline: str
    html: str
    paragraphs: list[str]
    excerpt: str
    site_name: str


class PageSession:
    """A page plus its network capture and Cloudflare/security-check guard."""

    def __init__(self, session: BrowserSession, ui: Any, reload_cooldown: float = 120.0) -> None:
        self.session = session
        self.capture = NetworkCapture(urlparse("https://placeholder").hostname or "")
        self.capture.attach(session.page)
        self.guard = ChallengeGuard(session, self.capture, ui, reload_cooldown)
        self.ui = ui

    @property
    def page(self) -> Page:
        return self.session.page

    async def goto(self, url: str, timeout: float = 60.0, settle: bool = True) -> int | None:
        page = await self.session.ensure_page(self.capture)
        self.capture.site_host = (urlparse(url).hostname or "").lower()
        self.capture.begin()
        try:
            response = await page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
        except PlaywrightTimeoutError as exc:
            raise FetchError(f"page took longer than {timeout:.0f}s to load") from exc
        except PlaywrightError as exc:
            raise FetchError(str(exc).splitlines()[0]) from exc
        status = response.status if response else None
        if status in (404, 410):
            raise ChapterNotFound(f"HTTP {status} for {url}")
        await self.guard.wait_until_clear(status)
        if settle:
            await self.settle()
            if await self.guard.blocked_reason(None):
                await self.guard.wait_until_clear(None)
                await self.settle()
        await self.capture.drain()
        return status

    async def settle(self, idle_ms: int = 6000) -> None:
        with contextlib.suppress(PlaywrightTimeoutError, PlaywrightError):
            await self.page.wait_for_load_state("networkidle", timeout=idle_ms)
        await asyncio.sleep(0.8)

    async def scroll_through(self, steps: int = 12) -> None:
        """Scroll down gradually so lazy-loaded images and text appear."""
        for _ in range(steps):
            with contextlib.suppress(PlaywrightError):
                at_bottom = await self.page.evaluate(
                    "() => { window.scrollBy(0, window.innerHeight * 0.9); "
                    "return window.innerHeight + window.scrollY >= document.body.scrollHeight - 4; }")
                if at_bottom:
                    break
            await asyncio.sleep(0.35)
        with contextlib.suppress(PlaywrightError):
            await self.page.evaluate("() => window.scrollTo(0, 0)")

    async def readable(self) -> Readable | None:
        try:
            result = await self.page.evaluate(READABILITY_JS)
        except PlaywrightError:
            result = None
        if not result or result.get("error") or not result.get("content"):
            return None
        url = self.page.url
        html = sanitize_html(result["content"], url)
        paragraphs = html_to_paragraphs(html)
        if not paragraphs:
            return None
        return Readable(title=(result.get("title") or "").strip(), byline=(result.get("byline") or "").strip(),
                        html=html, paragraphs=paragraphs, excerpt=(result.get("excerpt") or "").strip(),
                        site_name=(result.get("siteName") or "").strip())

    async def selector_text(self) -> tuple[str, list[str], str] | None:
        with contextlib.suppress(PlaywrightError):
            found = await self.page.evaluate(SELECTOR_TEXT_JS, CONTENT_SELECTORS)
            if found:
                selector, text, inner_html = found
                paragraphs = [re.sub(r"\s+", " ", line).strip() for line in text.split("\n")]
                return selector, [p for p in paragraphs if p], inner_html
        return None

    async def links(self) -> list[dict[str, Any]]:
        try:
            return await self.page.evaluate(LINKS_JS)
        except PlaywrightError:
            return []

    async def meta(self) -> dict[str, Any]:
        try:
            return await self.page.evaluate(META_JS)
        except PlaywrightError:
            return {}

    async def html(self) -> str:
        return await safe_content(self.page)

    async def title(self) -> str:
        return await safe_title(self.page)


def looks_blocked(paragraphs: list[str]) -> bool:
    """True if the 'content' is really a security-check box."""
    chars = sum(len(p) for p in paragraphs)
    return any(SECURITY_CHECK_TEXT_RE.search(p) for p in paragraphs) and chars < 3000


def normalize_link(url: str) -> str:
    return urldefrag(url)[0]


def same_site(a: str, b: str) -> bool:
    ha, hb = (urlparse(a).hostname or "").lower(), (urlparse(b).hostname or "").lower()
    strip = lambda h: h[4:] if h.startswith("www.") else h  # noqa: E731
    return strip(ha) == strip(hb)


def find_next_link(links: list[dict[str, Any]], current_url: str) -> str | None:
    """Best guess at the 'next chapter/page' link on a page."""
    current = normalize_link(current_url)
    candidates: list[tuple[int, str]] = []
    for link in links:
        href = normalize_link(link["href"])
        if href == current or not same_site(href, current_url):
            continue
        score = 0
        if "next" in link.get("rel", "").split():
            score += 5
        if NEXT_TEXT_RE.match(link.get("text", "")):
            score += 4
        cls = link.get("cls", "").lower()
        if re.search(r"(^|[\s_-])next([\s_-]|$)|nextchap|next-chap|btn-next", cls):
            score += 3
        if PREV_TEXT_RE.match(link.get("text", "")) or "prev" in cls:
            score -= 10
        if score > 0:
            # prefer URLs with the same digit-pattern as the current page
            if re.sub(r"\d+", "#", urlparse(href).path) == re.sub(r"\d+", "#", urlparse(current).path):
                score += 2
            candidates.append((score, href))
    if not candidates:
        return None
    candidates.sort(key=lambda c: -c[0])
    return candidates[0][1]


@contextlib.asynccontextmanager
async def temporary_page(browser_manager: Any, ui: Any) -> AsyncIterator[PageSession]:
    """A separate tab for quick look-ups (previews, scans) so they don't disturb running downloads."""
    shared = await browser_manager.ensure()
    page = await shared.context.new_page()
    session = BrowserSession(shared.context, page, shared.mode, owns_context=False)
    try:
        yield PageSession(session, ui)
    finally:
        await session.close()
