#!/usr/bin/env python3
"""WTR-LAB novel downloader for personal offline reading and local AI/TTS processing.

Drives a *headed* Chromium-family browser with Playwright, either by attaching to
your own Chrome/Edge over CDP (default) or by launching a persistent profile.
Chapter text is taken from intercepted JSON API responses when they contain clean
prose, with fallbacks to the rendered DOM and embedded Next.js data.

Run ``python scraper.py --help`` for all options.
"""

from __future__ import annotations

import argparse
import asyncio
import html as html_lib
import json
import os
import random
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Sequence
from urllib.parse import urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup
from playwright.async_api import BrowserContext, Page, Playwright, Response, async_playwright
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn
from rich.table import Table

from .epub_builder import EpubChapter, EpubMetadata, build_epub, detect_image_type, display_title

# --------------------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------------------

DEFAULT_CDP_URL = "http://localhost:9222"
CHAPTER_URL_RE = re.compile(r"/chapter-(\d+)(?=[/?#]|$)", re.I)
QUERY_CHAPTER_RE = re.compile(r"[?&](?:chapter_no|chapterNo|chapter_number|chapter)=(\d+)", re.I)
CHALLENGE_TITLE_MARKERS = ("just a moment", "attention required")
CHALLENGE_SELECTORS = (
    "#challenge-form, #challenge-running, #cf-challenge-running, .cf-browser-verification, "
    ".cf-turnstile, iframe[src*='challenges.cloudflare.com']"
)
# WTR-LAB's own in-page "Security Check Required" box (normal page title, Turnstile inside the chapter body).
SECURITY_CHECK_TEXT_RE = re.compile(
    r"security check required|please complete the security check|unusual reading activity|verify you are human",
    re.I,
)
SECURITY_CHECK_JS = """() => {
  const t = (document.body && document.body.innerText) || "";
  const m = t.match(/security check required|please complete the security check|unusual reading activity/i);
  return m ? m[0] : null;
}"""
BLOCK_STATUSES = {403, 429}
CHALLENGE_POLL_SECONDS = 3.0
MIN_CHAPTER_CHARS = 150
MAX_JSON_BODY_BYTES = 12 * 1024 * 1024

CONTENT_WAIT_SELECTOR = (
    ".chapter-body, #chapter-body, [class*='chapter-body'], [class*='chapter-content'], "
    ".reader-content, [class*='reader-content']"
)
DOM_PARAGRAPH_SELECTORS = (
    ".chapter-body p",
    "#chapter-body p",
    "[class*='chapter-body'] p",
    "[class*='chapter-content'] p",
    ".reader-content p",
    "[class*='reader-content'] p",
    "article p",
    "main p",
)
DOM_BLOCK_SELECTORS = (".chapter-body", "#chapter-body", "[class*='chapter-body']", "[class*='chapter-content']")
DOM_TITLE_SELECTORS = (
    "h1.chapter-title",
    "h2.chapter-title",
    "h3.chapter-title",
    ".chapter-title",
    "[class*='chapter-title']",
    "[class*='chapter-name']",
)
STRIP_TAGS = ("script", "style", "noscript", "svg", "button", "nav", "header", "footer", "form", "iframe")

PARAGRAPH_KEYS = {"body", "content", "paragraphs", "text", "chapter_body", "chapter_content", "lines", "html"}
STRONG_CHAPTER_KEYS = ("chapter_no", "chapterNo", "chapter_number", "chapterNumber")
LIST_NUMBER_KEYS = ("order", "chapter_no", "chapterNo", "chapter_number", "chapterNumber", "number", "no", "index")
TITLE_KEYS = ("chapter_title", "chapterTitle", "title", "name")
CHAPTER_COUNT_KEYS = (
    "chapter_count",
    "chapterCount",
    "chapters_count",
    "chaptersCount",
    "total_chapters",
    "totalChapters",
    "chapter_total",
    "last_chapter",
    "lastChapter",
)
NOVEL_TITLE_KEYS = ("title", "name", "novel_title", "en_title")
NOVEL_DESC_KEYS = ("description", "synopsis", "summary", "desc")
AUTHOR_KEYS = ("author", "authors", "author_name", "writer")
COVER_KEYS = ("image", "cover", "cover_url", "coverUrl", "thumbnail", "thumb", "poster", "img")

GLOSSARY_PLACEHOLDER_RE = re.compile(r"※\d+[⛬〓]?")
HTML_TAG_RE = re.compile(r"<[a-zA-Z/][^>]*>")
BASE64ISH_TOKEN_RE = re.compile(r"^[A-Za-z0-9+/=_:\-]{120,}$")
SITE_SUFFIX_RE = re.compile(r"\s*[|\-–—]\s*WTR[- ]?LAB.*$", re.I)
BOILERPLATE_RE = re.compile(r"wtr-lab\.com|^\s*(report chapter|next chapter|previous chapter)\s*$", re.I)
NEXT_F_RE = re.compile(r"^self\.__next_f\.push\((.*)\)\s*;?\s*$", re.S)
RSC_LINE_RE = re.compile(r"^([0-9a-zA-Z]+):(.*)$")


# --------------------------------------------------------------------------------------
# Data structures and errors
# --------------------------------------------------------------------------------------


class FetchError(Exception):
    """A chapter could not be fetched or parsed (retryable)."""


class RateLimited(FetchError):
    """The site's API answered HTTP 429 (retryable with a longer backoff)."""


class ChapterNotFound(FetchError):
    """The chapter does not exist or redirects elsewhere (not retried)."""


class SessionError(Exception):
    """The browser session could not be opened."""


@dataclass
class ChapterRef:
    number: int
    url: str
    title: str | None = None


@dataclass
class ChapterRecord:
    chapter_number: int
    title: str
    url: str
    paragraphs: list[str]
    source: str

    @property
    def raw_text(self) -> str:
        return "\n\n".join(self.paragraphs)

    def to_json(self) -> dict[str, Any]:
        return {
            "chapter_number": self.chapter_number,
            "title": self.title,
            "url": self.url,
            "paragraphs": self.paragraphs,
            "raw_text": self.raw_text,
            "source": self.source,
            "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }


@dataclass
class NovelInfo:
    title: str
    author: str
    description: str
    cover_url: str | None
    source_url: str
    slug: str
    chapter_count: int | None
    chapter_count_source: str
    cover_file: str | None = None

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "NovelInfo":
        names = cls.__dataclass_fields__.keys()
        return cls(**{k: data.get(k) for k in names})  # type: ignore[arg-type]


@dataclass
class CapturedPayload:
    url: str
    method: str
    status: int
    resource_type: str
    post_data: str | None
    data: Any


@dataclass
class DebugEntry:
    url: str
    method: str
    status: int
    resource_type: str
    content_type: str
    summary: str
    saved_as: str | None = None


@dataclass
class ParagraphCandidate:
    origin: str
    path: str
    paragraphs: list[str]
    score: float

    @property
    def chars(self) -> int:
        return sum(len(p) for p in self.paragraphs)

    @property
    def has_placeholders(self) -> bool:
        return any(GLOSSARY_PLACEHOLDER_RE.search(p) for p in self.paragraphs)


@dataclass
class ExtractionReport:
    api_candidates: list[ParagraphCandidate] = field(default_factory=list)
    skipped_payloads: list[str] = field(default_factory=list)
    dom: ParagraphCandidate | None = None
    embedded: list[ParagraphCandidate] = field(default_factory=list)
    chosen: ParagraphCandidate | None = None
    title_source: str = ""


# --------------------------------------------------------------------------------------
# Generic helpers
# --------------------------------------------------------------------------------------


def as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def first_str(d: dict[str, Any], keys: Sequence[str]) -> str | None:
    for key in keys:
        value = d.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def walk_json(
    obj: Any, path: tuple[str, ...] = (), parent: Any = None, depth: int = 0, max_depth: int = 14
) -> Iterator[tuple[tuple[str, ...], Any, Any]]:
    """Yield ``(path, value, parent)`` for every node of a JSON structure."""
    yield path, obj, parent
    if depth >= max_depth:
        return
    if isinstance(obj, dict):
        for key, value in obj.items():
            yield from walk_json(value, path + (str(key),), obj, depth + 1, max_depth)
    elif isinstance(obj, list):
        for index, value in enumerate(obj):
            yield from walk_json(value, path + (f"[{index}]",), obj, depth + 1, max_depth)


def last_key(path: tuple[str, ...]) -> str:
    for part in reversed(path):
        if not part.startswith("["):
            return part
    return ""


def path_str(path: tuple[str, ...]) -> str:
    return ".".join(path).replace(".[", "[") or "<root>"


SENSITIVE_KEY_RE = re.compile(r"token|secret|password|session|cookie|ip_?address|email|user_?id|^uid$", re.I)


def redact(obj: Any) -> Any:
    """Replace values of credential/identity-looking keys so debug output is safe to share."""
    if isinstance(obj, dict):
        return {k: ("<redacted>" if SENSITIVE_KEY_RE.search(str(k)) and isinstance(v, (str, int)) and not isinstance(v, bool)
                    else redact(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    return obj


def summarize_json(obj: Any, depth: int = 0, max_depth: int = 3, max_items: int = 10) -> str:
    """Compact one-line description of a JSON structure's shape (for --debug-network)."""
    if isinstance(obj, dict):
        if depth >= max_depth:
            return f"{{…{len(obj)} keys}}"
        items = [
            f"{k}: " + ("<redacted>" if SENSITIVE_KEY_RE.search(str(k)) and not isinstance(v, (dict, list, bool)) and k not in ("chapter_id", "raw_id")
                        else summarize_json(v, depth + 1, max_depth, max_items))
            for k, v in list(obj.items())[:max_items]
        ]
        if len(obj) > max_items:
            items.append(f"…+{len(obj) - max_items}")
        return "{" + ", ".join(items) + "}"
    if isinstance(obj, list):
        if not obj:
            return "[]"
        return f"[{len(obj)}× {summarize_json(obj[0], depth + 1, max_depth, max_items)}]"
    if isinstance(obj, str):
        preview = obj[:24].replace("\n", " ")
        return f"str({len(obj)}) {preview!r}" + ("…" if len(obj) > 24 else "")
    return type(obj).__name__ if obj is None else repr(obj)


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def normalize_novel_url(url: str) -> str:
    url = url.strip()
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    parsed = urlparse(url)
    path = re.sub(r"/chapter-\d+/?$", "", parsed.path, flags=re.I).rstrip("/")
    return urlunparse((parsed.scheme, parsed.netloc, path, "", "", ""))


def slug_from_url(novel_url: str) -> str:
    segments = [s for s in urlparse(novel_url).path.split("/") if s]
    if not segments:
        return "novel"
    seg = segments[-1]
    if seg.isdigit():
        seg = f"novel-{seg}"
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", seg).strip("-.")
    return slug or "novel"


def build_chapter_url(template: str, novel_url: str, number: int) -> str:
    return template.format(novel_url=novel_url, n=number)


def clean_title(title: str) -> str:
    title = SITE_SUFFIX_RE.sub("", title or "").strip()
    # "Headline | Site name" / "Headline - Site" → "Headline" (only when the tail is short, like a site name)
    trimmed = re.sub(r"\s+[|–—·]\s+[^|–—·]{1,40}$|\s+-\s+[^-]{1,30}$", "", title).strip()
    if len(trimmed) >= 3:
        title = trimmed
    title = re.sub(r"^Read\s+", "", title, flags=re.I)
    title = re.sub(r"\s+(?:Novel\s+)?Online(?:\s+(?:for\s+)?Free)?$", "", title, flags=re.I)
    return title.strip()


# --------------------------------------------------------------------------------------
# Paragraph extraction
# --------------------------------------------------------------------------------------


def clean_paragraphs(items: Sequence[str]) -> list[str]:
    """Normalise raw paragraph strings (strip HTML, entities, boilerplate, blank lines)."""
    out: list[str] = []
    for item in items:
        if HTML_TAG_RE.search(item):
            soup = BeautifulSoup(item, "lxml")
            blocks = soup.find_all("p")
            pieces = [b.get_text(" ", strip=True) for b in blocks] if blocks else soup.get_text("\n").split("\n")
        else:
            pieces = html_lib.unescape(item).split("\n")
        for piece in pieces:
            text = re.sub(r"[ \t\u00a0\u3000]+", " ", piece).strip()
            if not text:
                continue
            if BOILERPLATE_RE.search(text) and len(text) < 160:
                continue
            out.append(text)
    return out


def split_text_block(text: str) -> list[str]:
    return clean_paragraphs([text])


def looks_like_prose(paragraphs: Sequence[str]) -> bool:
    """Reject URL lists, label lists and encrypted/base64 blobs."""
    if not paragraphs:
        return False
    joined = " ".join(paragraphs)
    if not joined.strip():
        return False
    urlish = sum(1 for p in paragraphs if p.startswith(("http://", "https://", "/")))
    if urlish > len(paragraphs) / 2:
        return False
    blob_chars = sum(len(tok) for tok in joined.split() if BASE64ISH_TOKEN_RE.match(tok))
    if blob_chars > 0.5 * len(joined):
        return False
    if len(paragraphs) > 5 and len(joined) / len(paragraphs) < 15:
        return False
    return True


def json_paragraph_candidates(data: Any, origin: str) -> list[ParagraphCandidate]:
    candidates: list[ParagraphCandidate] = []
    for path, value, _parent in walk_json(data):
        key = last_key(path).lower()
        paragraphs: list[str] | None = None
        if isinstance(value, list) and value:
            strings = [v for v in value if isinstance(v, str)]
            if strings and len(strings) >= max(1, int(len(value) * 0.8)):
                paragraphs = clean_paragraphs(strings)
        elif isinstance(value, str) and len(value) >= MIN_CHAPTER_CHARS and key in PARAGRAPH_KEYS:
            paragraphs = split_text_block(value)
        if not paragraphs:
            continue
        total = sum(len(p) for p in paragraphs)
        if total < MIN_CHAPTER_CHARS or not looks_like_prose(paragraphs):
            continue
        score = total * (1.5 if key in PARAGRAPH_KEYS else 1.0)
        candidates.append(ParagraphCandidate(origin=origin, path=path_str(path), paragraphs=paragraphs, score=score))
    candidates.sort(key=lambda c: c.score, reverse=True)
    return candidates


def chapter_id_map(payloads: Sequence[CapturedPayload]) -> dict[int, int]:
    """Map internal chapter ids to chapter numbers, e.g. ``{"chapter": {"id": 27691930, "order": 1}}``."""
    mapping: dict[int, int] = {}
    for payload in payloads:
        for path, value, _parent in walk_json(payload.data, max_depth=6):
            if not isinstance(value, dict):
                continue
            lowered = [p.lower() for p in path]
            if not any("chapter" in p for p in lowered) or any("next" in p or "prev" in p for p in lowered):
                continue
            cid, order = as_int(value.get("id")), as_int(value.get("order"))
            if cid and order is not None and cid != order:
                mapping[cid] = order
    return mapping


def request_chapter_hints(payload: CapturedPayload, id_map: dict[int, int] | None = None) -> set[int]:
    hints: set[int] = set()
    for regex in (CHAPTER_URL_RE, QUERY_CHAPTER_RE):
        match = regex.search(payload.url)
        if match:
            hints.add(int(match.group(1)))
    if id_map:  # e.g. /api/v2/reader/content/v1/ai/<raw_id>/<chapter_id>/en/...
        for segment in re.findall(r"(?<=/)\d{4,}(?=/|$)", urlparse(payload.url).path):
            if int(segment) in id_map:
                hints.add(id_map[int(segment)])
    if payload.post_data:
        try:
            body = json.loads(payload.post_data)
        except (ValueError, TypeError):
            body = None
        if body is not None:
            for _path, value, _parent in walk_json(body, max_depth=3):
                if isinstance(value, dict):
                    for key in STRONG_CHAPTER_KEYS:
                        number = as_int(value.get(key))
                        if number is not None:
                            hints.add(number)
    return hints


def data_chapter_hints(data: Any, id_map: dict[int, int] | None = None) -> set[int]:
    hints: set[int] = set()
    for path, value, _parent in walk_json(data, max_depth=6):
        if not isinstance(value, dict):
            continue
        lowered = [p.lower() for p in path]
        if any("next" in p or "prev" in p for p in lowered):
            continue
        keys: list[str] = list(STRONG_CHAPTER_KEYS)
        if any("chapter" in p for p in lowered):
            keys.append("order")
        for key in keys:
            number = as_int(value.get(key))
            if number is not None:
                hints.add(number)
        if id_map:
            cid = as_int(value.get("chapter_id"))
            if cid in id_map:
                hints.add(id_map[cid])  # type: ignore[index]
    return hints


IGNORED_PAYLOAD_RE = re.compile(r"/terms/|glossar|/auth/|sentry\.io|/event/|/library/|/user/", re.I)


def payload_matches_chapter(payload: CapturedPayload, number: int, id_map: dict[int, int] | None = None) -> bool:
    """Discard prefetched neighbour chapters when the payload says which chapter it is."""
    if IGNORED_PAYLOAD_RE.search(payload.url):
        return False
    req = request_chapter_hints(payload, id_map)
    if req:
        return number in req
    data = data_chapter_hints(payload.data, id_map)
    if data:
        return number in data
    return True


def payload_title(data: Any, number: int) -> str | None:
    for path, value, _parent in walk_json(data, max_depth=7):
        if not isinstance(value, dict):
            continue
        if any("next" in p.lower() or "prev" in p.lower() for p in path):
            continue
        for key in (*STRONG_CHAPTER_KEYS, "order"):
            if as_int(value.get(key)) == number:
                title = first_str(value, TITLE_KEYS)
                if title and len(title) <= 300:
                    return title
    return None


def strip_tags(soup: BeautifulSoup) -> None:
    for tag in soup.find_all(STRIP_TAGS):
        tag.decompose()


def dom_paragraphs(soup: BeautifulSoup) -> ParagraphCandidate | None:
    """Extract chapter paragraphs from rendered HTML."""
    for selector in DOM_PARAGRAPH_SELECTORS:
        elements = soup.select(selector)
        paragraphs = clean_paragraphs([el.get_text(" ", strip=True) for el in elements])
        if sum(len(p) for p in paragraphs) >= MIN_CHAPTER_CHARS and looks_like_prose(paragraphs):
            return ParagraphCandidate("dom", selector, paragraphs, float(sum(len(p) for p in paragraphs)))
    for selector in DOM_BLOCK_SELECTORS:
        element = soup.select_one(selector)
        if element is None:
            continue
        paragraphs = clean_paragraphs(element.get_text("\n").split("\n"))
        if sum(len(p) for p in paragraphs) >= MIN_CHAPTER_CHARS and looks_like_prose(paragraphs):
            return ParagraphCandidate("dom", selector + " (text)", paragraphs, float(sum(len(p) for p in paragraphs)))
    # Last resort: the container with the most text in direct <p> children.
    best: tuple[int, list[str], str] | None = None
    for container in soup.find_all(["div", "section", "article", "main"]):
        ps = container.find_all("p", recursive=False)
        if len(ps) < 3:
            continue
        paragraphs = clean_paragraphs([p.get_text(" ", strip=True) for p in ps])
        total = sum(len(p) for p in paragraphs)
        if total >= MIN_CHAPTER_CHARS and looks_like_prose(paragraphs) and (best is None or total > best[0]):
            classes = ".".join(container.get("class") or [])
            best = (total, paragraphs, f"{container.name}.{classes}" if classes else container.name)
    if best:
        return ParagraphCandidate("dom", f"largest <p> container: {best[2]}", best[1], float(best[0]))
    return None


def dom_chapter_title(soup: BeautifulSoup) -> str | None:
    for selector in DOM_TITLE_SELECTORS:
        el = soup.select_one(selector)
        if el:
            text = el.get_text(" ", strip=True)
            if 0 < len(text) <= 300:
                return text
    for tag in ("h1", "h2", "h3"):
        for el in soup.find_all(tag):
            text = el.get_text(" ", strip=True)
            if re.search(r"\bchapter\b", text, re.I) and len(text) <= 300:
                return text
    return None


def parse_rsc_text(text: str) -> list[Any]:
    """Parse JSON rows out of a React Server Components (Next.js app router) stream."""
    rows: list[Any] = []
    for line in text.split("\n"):
        match = RSC_LINE_RE.match(line)
        if not match:
            continue
        body = match.group(2)
        if body[:1] in ("[", "{"):
            try:
                rows.append(json.loads(body))
            except ValueError:
                continue
    return rows


def embedded_json_sources(soup: BeautifulSoup) -> list[tuple[str, Any]]:
    """Return ``(name, data)`` for ``__NEXT_DATA__`` and ``self.__next_f`` payloads in the HTML."""
    sources: list[tuple[str, Any]] = []
    node = soup.find("script", id="__NEXT_DATA__")
    if node and node.string:
        try:
            sources.append(("__NEXT_DATA__", json.loads(node.string)))
        except ValueError:
            pass
    chunks: list[str] = []
    for script in soup.find_all("script"):
        text = script.string or ""
        if "__next_f" not in text:
            continue
        match = NEXT_F_RE.match(text.strip())
        if not match:
            continue
        try:
            arr = json.loads(match.group(1))
        except ValueError:
            continue
        if isinstance(arr, list) and len(arr) >= 2 and isinstance(arr[1], str):
            chunks.append(arr[1])
    if chunks:
        rows = parse_rsc_text("".join(chunks))
        if rows:
            sources.append(("__next_f", rows))
    return sources


def extract_chapter(
    number: int,
    url: str,
    payloads: Sequence[CapturedPayload],
    page_html: str,
    page_title: str,
    prefer: str,
    toc_title: str | None = None,
    rendered_text: tuple[str, str] | None = None,
) -> tuple[ChapterRecord | None, ExtractionReport]:
    """Choose the best chapter text from API payloads, the DOM and embedded Next.js data.

    ``rendered_text`` is ``(selector, element.innerText)`` read from the live page. innerText follows
    the visual layout, so inline glossary-term elements don't split sentences apart.
    """
    report = ExtractionReport()
    api_title: str | None = None
    id_map = chapter_id_map(payloads)
    for payload in payloads:
        if not payload_matches_chapter(payload, number, id_map):
            report.skipped_payloads.append(payload.url)
            continue
        report.api_candidates.extend(json_paragraph_candidates(payload.data, payload.url))
        found = payload_title(payload.data, number)
        if found and not GLOSSARY_PLACEHOLDER_RE.search(found):
            api_title = api_title or found
    report.api_candidates.sort(key=lambda c: c.score, reverse=True)

    soup = BeautifulSoup(page_html, "lxml")
    embedded_title: str | None = None
    for name, data in embedded_json_sources(soup):
        report.embedded.extend(json_paragraph_candidates(data, name))
        embedded_title = embedded_title or payload_title(data, number)
    report.embedded.sort(key=lambda c: c.score, reverse=True)

    dom_title = dom_chapter_title(soup)
    strip_tags(soup)
    report.dom = None
    if rendered_text is not None:
        selector, text = rendered_text
        paragraphs = clean_paragraphs(text.split("\n"))
        if sum(len(p) for p in paragraphs) >= MIN_CHAPTER_CHARS and looks_like_prose(paragraphs):
            report.dom = ParagraphCandidate("dom", f"{selector} (rendered text)", paragraphs, float(sum(len(p) for p in paragraphs)))
    if report.dom is None:
        report.dom = dom_paragraphs(soup)

    api_best = report.api_candidates[0] if report.api_candidates else None
    emb_best = report.embedded[0] if report.embedded else None
    clean = lambda c: c if c is not None and not c.has_placeholders else None  # noqa: E731
    if prefer == "api":
        order = [api_best, emb_best, report.dom]
    elif prefer == "dom":
        order = [report.dom, api_best, emb_best]
    else:  # auto: clean API text first, then the rendered DOM (glossary terms already substituted)
        order = [clean(api_best), report.dom, clean(emb_best), api_best, emb_best]
    def genuine(c: ParagraphCandidate | None) -> ParagraphCandidate | None:
        if c is None:
            return None
        hits = sum(1 for p in c.paragraphs if SECURITY_CHECK_TEXT_RE.search(p))
        return None if hits and c.chars < 3000 else c

    order = [genuine(c) for c in order]
    report.chosen = next((c for c in order if c is not None), None)
    if report.chosen is None:
        return None, report

    title_options = [
        (api_title, "api"),
        (embedded_title, "embedded"),
        (dom_title, "dom"),
        (toc_title, "toc"),
        (clean_title(page_title) if re.search(r"chapter", page_title or "", re.I) else None, "page-title"),
    ]
    title, report.title_source = next(((t, s) for t, s in title_options if t), (f"Chapter {number}", "default"))
    title = re.sub(r"\s+", " ", title).strip()

    paragraphs = list(report.chosen.paragraphs)
    # A rendered "Chapter N: ..." heading at the top is the best title (glossary terms filled in).
    if paragraphs and len(paragraphs[0]) <= 200 and re.match(rf"^\s*Chapter\s*{number}\b", paragraphs[0], re.I) \
            and not GLOSSARY_PLACEHOLDER_RE.search(paragraphs[0]):
        title, report.title_source = paragraphs[0].strip(), f"{report.chosen.origin} heading"
        paragraphs = paragraphs[1:]
    elif paragraphs and paragraphs[0].strip().lower() == title.lower():
        paragraphs = paragraphs[1:]
    source = "api" if report.chosen.origin not in ("dom", "__NEXT_DATA__", "__next_f") else report.chosen.origin
    record = ChapterRecord(chapter_number=number, title=title, url=url, paragraphs=paragraphs, source=source)
    return record, report


# --------------------------------------------------------------------------------------
# Table-of-contents / metadata extraction
# --------------------------------------------------------------------------------------


def _author_value(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, dict):
        return first_str(value, ("name", "title", "en_name"))
    if isinstance(value, list):
        names = [n for n in (_author_value(v) for v in value) if n]
        return ", ".join(names) or None
    return None


def find_novel_dict(
    sources: Sequence[Any], page_title: str | None = None
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Find the JSON object describing *this* novel (not a recommended/related one)."""
    wanted = (page_title or "").strip().lower()
    best: dict[str, Any] | None = None
    best_parent: dict[str, Any] | None = None
    best_score, best_depth = 0, 10**6
    for source in sources:
        for path, value, parent in walk_json(source, max_depth=10):
            if not isinstance(value, dict):
                continue
            score = 0
            if first_str(value, NOVEL_TITLE_KEYS):
                score += 2
            if first_str(value, NOVEL_DESC_KEYS):
                score += 3
            if any(k in value for k in AUTHOR_KEYS):
                score += 2
            if first_str(value, COVER_KEYS):
                score += 1
            if any(k in value for k in CHAPTER_COUNT_KEYS):
                score += 2
            if isinstance(parent, dict) and any(k in parent for k in CHAPTER_COUNT_KEYS):
                score += 1
            if score < 5:
                continue
            title = (first_str(value, NOVEL_TITLE_KEYS) or "").lower()
            if wanted and title and (title == wanted or title in wanted):
                score += 4  # matches the page's <h1>/og:title
            if any(part.startswith("[") for part in path):
                score -= 2  # items of lists are usually recommendations / related novels
            if score > best_score or (score == best_score and len(path) < best_depth):
                best, best_score, best_depth = value, score, len(path)
                best_parent = parent if isinstance(parent, dict) else None
    if best is None:
        return None, None
    return best, best_parent


def _novel_scopes(novel: dict[str, Any] | None, parent: dict[str, Any] | None) -> list[dict[str, Any]]:
    if novel is None:
        return []
    scopes = [novel]
    scopes.extend(v for v in novel.values() if isinstance(v, dict))
    if parent is not None:
        scopes.append(parent)
    return scopes


def json_chapter_list(sources: Sequence[Any]) -> list[tuple[int, str | None, str | None]]:
    """Find the most plausible list of ``{order, title}``-style chapter objects."""
    best: list[tuple[int, str | None, str | None]] = []
    best_score = -1
    for source in sources:
        for path, value, _parent in walk_json(source):
            if not isinstance(value, list) or len(value) < 2:
                continue
            dicts = [v for v in value if isinstance(v, dict)]
            if len(dicts) < 0.8 * len(value):
                continue
            entries: list[tuple[int, str | None, str | None]] = []
            used_index = False
            for d in dicts:
                number, key_used = None, None
                for key in LIST_NUMBER_KEYS:
                    number = as_int(d.get(key))
                    if number is not None:
                        key_used = key
                        break
                title = first_str(d, TITLE_KEYS)
                if number is None or title is None:
                    continue
                used_index = used_index or key_used == "index"
                link = first_str(d, ("url", "href", "link", "slug"))
                entries.append((number, title, link if link and CHAPTER_URL_RE.search("/" + link.lstrip("/")) else None))
            if len(entries) < 2 or len(entries) < 0.8 * len(dicts):
                continue
            numbers = [e[0] for e in entries]
            if len(set(numbers)) < 0.9 * len(numbers):
                continue
            if used_index and min(numbers) == 0:
                entries = [(n + 1, t, u) for n, t, u in entries]
            score = len(entries) + (1000 if "chapter" in path_str(path).lower() else 0)
            if score > best_score:
                best, best_score = entries, score
    return best


def anchor_chapters(soup: BeautifulSoup, novel_url: str) -> dict[int, tuple[str, str]]:
    base_path = urlparse(novel_url).path.rstrip("/")
    slug = slug_from_url(novel_url)
    strict: dict[int, tuple[str, str]] = {}
    loose: dict[int, tuple[str, str]] = {}
    for a in soup.find_all("a", href=True):
        absolute = urljoin(novel_url + "/", a["href"])
        path = urlparse(absolute).path
        match = CHAPTER_URL_RE.search(path)
        if not match:
            continue
        number = int(match.group(1))
        text = a.get_text(" ", strip=True)
        if path.startswith(base_path + "/chapter-"):
            strict.setdefault(number, (absolute.split("#")[0], text))
        elif slug in path:
            loose.setdefault(number, (absolute.split("#")[0], text))
    return strict or loose


def extract_novel_info(
    soup: BeautifulSoup, sources: Sequence[Any], novel_url: str, slug: str
) -> tuple[NovelInfo, dict[str, Any] | None, dict[str, Any] | None]:
    h1 = soup.find("h1")
    og = soup.find("meta", attrs={"property": "og:title"})
    heading = h1.get_text(" ", strip=True) if h1 else clean_title(og.get("content", "")) if og else None
    novel, parent = find_novel_dict(sources, heading)
    scopes = _novel_scopes(novel, parent)

    def from_scopes(keys: Sequence[str]) -> str | None:
        for scope in scopes:
            value = first_str(scope, keys)
            if value:
                return value
        return None

    meta = lambda prop: (soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop}))  # noqa: E731
    og_title = meta("og:title")
    og_desc = meta("og:description") or meta("description")
    og_image = meta("og:image")

    title = from_scopes(NOVEL_TITLE_KEYS) or (h1.get_text(" ", strip=True) if h1 else None)
    if not title and og_title and og_title.get("content"):
        title = og_title["content"]
    title = clean_title(title or slug.replace("-", " ").title())

    author: str | None = None
    for scope in scopes:
        for key in AUTHOR_KEYS:
            if key in scope:
                author = _author_value(scope[key])
                if author:
                    break
        if author:
            break
    if not author:
        text = soup.get_text("\n")
        match = re.search(r"Authors?\s*[:：]\s*([^\n]{1,100})", text)
        author = match.group(1).strip() if match else None

    description = from_scopes(NOVEL_DESC_KEYS) or (og_desc.get("content") if og_desc else None) or ""
    if HTML_TAG_RE.search(description):
        description = BeautifulSoup(description, "lxml").get_text("\n", strip=True)

    cover = from_scopes(COVER_KEYS) or (og_image.get("content") if og_image else None)
    cover_url = urljoin(novel_url, cover) if cover else None

    count, count_source = None, "unknown"
    for scope in scopes:
        for key in CHAPTER_COUNT_KEYS:
            value = as_int(scope.get(key))
            if value:
                count, count_source = value, f"json:{key}"
                break
        if count:
            break

    info = NovelInfo(
        title=title,
        author=author or "Unknown",
        description=html_lib.unescape(description).strip(),
        cover_url=cover_url,
        source_url=novel_url,
        slug=slug,
        chapter_count=count,
        chapter_count_source=count_source,
    )
    return info, novel, parent


def assemble_refs(
    novel_url: str,
    template: str,
    json_entries: Sequence[tuple[int, str | None, str | None]],
    anchors: dict[int, tuple[str, str]],
    count: int | None,
) -> list[ChapterRef]:
    refs: dict[int, ChapterRef] = {}
    for number, title, link in json_entries:
        if number < 1:
            continue
        url = urljoin(novel_url + "/", link) if link else build_chapter_url(template, novel_url, number)
        refs[number] = ChapterRef(number, url, title)
    for number, (url, text) in anchors.items():
        if number < 1:
            continue
        if number in refs:
            refs[number].url = url
            if not refs[number].title and 0 < len(text) <= 150:
                refs[number].title = text
        else:
            refs[number] = ChapterRef(number, url, text if 0 < len(text) <= 150 else None)
    max_number = max([count or 0, *refs.keys()]) if (refs or count) else 0
    for number in range(1, max_number + 1):
        if number not in refs:
            refs[number] = ChapterRef(number, build_chapter_url(template, novel_url, number), None)
    return [refs[n] for n in sorted(refs)]


# --------------------------------------------------------------------------------------
# Network capture
# --------------------------------------------------------------------------------------


class NetworkCapture:
    """Collects JSON fetch/XHR payloads and main-document statuses via ``page.on("response")``."""

    def __init__(self, site_host: str) -> None:
        self.site_host = site_host.lower()
        self.payloads: list[CapturedPayload] = []
        self.debug_entries: list[DebugEntry] = []
        self.last_document_status: int | None = None
        self.rate_limited = False
        self._pending: set[asyncio.Future[None]] = set()
        self._pages: set[int] = set()
        self._page: Page | None = None

    def attach(self, page: Page) -> None:
        self._page = page
        if id(page) not in self._pages:
            page.on("response", self._on_response)
            self._pages.add(id(page))

    def begin(self) -> None:
        self.payloads = []
        self.debug_entries = []
        self.rate_limited = False

    def _same_site(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return host == self.site_host or host.endswith("." + self.site_host) or self.site_host.endswith("." + host)

    def _on_response(self, response: Response) -> None:
        try:
            request = response.request
            if self._page is not None and request.is_navigation_request() and response.frame == self._page.main_frame:
                self.last_document_status = response.status
            resource_type = request.resource_type
            content_type = (response.headers.get("content-type") or "").lower()
        except PlaywrightError:
            return
        is_data = resource_type in ("fetch", "xhr") or "json" in content_type or "x-component" in content_type
        if not is_data:
            return
        if response.status == 429 and self._same_site(response.url):
            self.rate_limited = True
        task = asyncio.ensure_future(self._read(response, resource_type, content_type))
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def _read(self, response: Response, resource_type: str, content_type: str) -> None:
        request = response.request
        try:
            method = request.method
            post_data = request.post_data
        except (PlaywrightError, UnicodeDecodeError):
            method, post_data = "?", None
        entry = DebugEntry(response.url, method, response.status, resource_type, content_type, "")
        self.debug_entries.append(entry)
        try:
            body = await response.body()
        except PlaywrightError as exc:
            entry.summary = f"(body unavailable: {str(exc).splitlines()[0][:80]})"
            return
        if len(body) > MAX_JSON_BODY_BYTES:
            entry.summary = f"(skipped: {len(body):,} bytes)"
            return
        text = body.decode("utf-8", errors="replace")
        data: Any = None
        if "x-component" in content_type:
            rows = parse_rsc_text(text)
            data = rows or None
        else:
            try:
                data = json.loads(text)
            except ValueError:
                data = None
        if data is None:
            entry.summary = f"(non-JSON, {len(body):,} bytes)"
            return
        entry.summary = "(login/session data hidden)" if re.search(r"/auth/|session", response.url, re.I) else summarize_json(data)
        self.payloads.append(CapturedPayload(response.url, method, response.status, resource_type, post_data, data))

    async def drain(self, timeout: float = 10.0) -> None:
        if self._pending:
            await asyncio.wait(list(self._pending), timeout=timeout)


# --------------------------------------------------------------------------------------
# Terminal UI
# --------------------------------------------------------------------------------------


class RunUI:
    """Rich progress display: an overall chapter bar plus a status/countdown line."""

    def __init__(self, console: Console) -> None:
        self.console = console
        self.progress = Progress(
            SpinnerColumn(),
            TextColumn("{task.description}"),
            BarColumn(bar_width=None),
            TextColumn("{task.fields[info]}"),
            console=console,
            refresh_per_second=8,
            expand=True,
        )
        self.overall = self.progress.add_task("[bold cyan]Chapters", total=None, info="")
        self.status = self.progress.add_task("Starting…", total=None, info="")

    def __enter__(self) -> "RunUI":
        self.progress.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.progress.stop()

    def log(self, message: str) -> None:
        self.progress.console.print(message)

    def bell(self) -> None:
        self.console.file.write("\a")
        self.console.file.flush()

    def challenge_started(self, reason: str) -> None:
        self.bell()
        self.log(
            Panel(
                f"[bold]{escape(reason)}[/bold]\n\n"
                "Switch to the browser window and solve the challenge (or reload the page once you're no longer "
                "rate-limited). The download resumes automatically when the page is clear.\n"
                f"[dim]Polling every {CHALLENGE_POLL_SECONDS:.0f}s • Ctrl+C to stop (progress is saved)[/dim]",
                title="⚠  Action needed in browser",
                border_style="yellow",
            )
        )

    def challenge_cleared(self) -> None:
        self.bell()
        self.log("[green]✓ Challenge cleared — resuming.[/green]")
        self.set_status("Resuming…")

    def set_total(self, total: int) -> None:
        self.progress.update(self.overall, total=total, completed=0, info=f"0/{total}")

    def advance(self, info: str) -> None:
        self.progress.update(self.overall, advance=1, info=info)

    def set_status(self, description: str, info: str = "") -> None:
        self.progress.update(self.status, description=description, info=info, total=None, completed=0)

    async def countdown(self, seconds: float, label: str) -> None:
        seconds = max(0.0, seconds)
        self.progress.update(self.status, description=label, total=seconds or 1, completed=0, info=f"{seconds:5.1f}s")
        start = time.monotonic()
        while True:
            remaining = seconds - (time.monotonic() - start)
            if remaining <= 0:
                break
            self.progress.update(self.status, completed=seconds - remaining, info=f"{remaining:5.1f}s left")
            await asyncio.sleep(min(0.2, remaining))
        self.progress.update(self.status, completed=seconds or 1, info="")


# --------------------------------------------------------------------------------------
# Browser session and Cloudflare guard
# --------------------------------------------------------------------------------------


@dataclass
class BrowserSession:
    context: BrowserContext
    page: Page
    mode: str
    owns_context: bool
    reopen: Any = None   # async () -> BrowserSession: reconnects/relaunches the browser after it was closed

    async def ensure_page(self, capture: NetworkCapture) -> Page:
        """Re-open a tab if the user closed ours; reconnect if the whole browser went away."""
        if self.page.is_closed():
            try:
                self.page = await self.context.new_page()
            except PlaywrightError:
                await self.revive()
        capture.attach(self.page)
        return self.page

    async def revive(self) -> None:
        """Replace this session's browser/context/page with fresh ones (same object, so guards keep working)."""
        if self.reopen is None:
            raise FetchError("the browser window was closed")
        fresh = await self.reopen()
        self.context, self.page, self.mode, self.owns_context = fresh.context, fresh.page, fresh.mode, fresh.owns_context

    async def close(self) -> None:
        try:
            if self.owns_context:
                await self.context.close()
            elif not self.page.is_closed():
                await self.page.close()
        except PlaywrightError:
            pass


def chrome_launch_help() -> str:
    return (
        "Start Chrome with remote debugging (use a dedicated profile dir; Chrome 136+ ignores the flag on the default profile):\n"
        '  Windows : & "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe" --remote-debugging-port=9222 --user-data-dir="$env:LOCALAPPDATA\\wtr-chrome" --disable-background-timer-throttling --disable-backgrounding-occluded-windows --disable-renderer-backgrounding\n'
        '  macOS   : "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --remote-debugging-port=9222 --user-data-dir="$HOME/.wtr-chrome"\n'
        '  Linux   : google-chrome --remote-debugging-port=9222 --user-data-dir="$HOME/.wtr-chrome"\n'
        "Then check http://localhost:9222/json/version opens, or use --profile-dir ./chrome_profile instead."
    )


async def open_session(pw: Playwright, args: argparse.Namespace) -> BrowserSession:
    if args.profile_dir:
        kwargs: dict[str, Any] = {
            "user_data_dir": str(Path(args.profile_dir).expanduser().resolve()),
            "headless": bool(args.headless),
            "no_viewport": True,
            "args": ["--disable-background-timer-throttling", "--disable-backgrounding-occluded-windows",
                     "--disable-renderer-backgrounding"],
        }
        if args.channel:
            kwargs["channel"] = args.channel
        try:
            context = await pw.chromium.launch_persistent_context(**kwargs)
        except PlaywrightError as exc:
            hint = (
                "Run `playwright install chromium`, or pass --channel chrome / --channel msedge to use an installed browser."
            )
            raise SessionError(f"Could not launch browser: {str(exc).splitlines()[0]}\n{hint}") from exc
        page = context.pages[0] if context.pages else await context.new_page()
        session = BrowserSession(context, page, "profile", True)
        session.reopen = lambda: open_session(pw, args)
        return session

    try:
        browser = await pw.chromium.connect_over_cdp(args.cdp_url, timeout=15_000)
    except PlaywrightError as exc:
        raise SessionError(
            f"Could not connect to {args.cdp_url}: {str(exc).splitlines()[0]}\n\n{chrome_launch_help()}"
        ) from exc
    context = browser.contexts[0] if browser.contexts else await browser.new_context()
    page = await context.new_page()
    session = BrowserSession(context, page, "cdp", False)
    session.reopen = lambda: open_session(pw, args)
    return session


async def safe_title(page: Page) -> str:
    try:
        return await page.title()
    except PlaywrightError:
        return ""


async def safe_content(page: Page) -> str:
    for _ in range(3):
        try:
            return await page.content()
        except PlaywrightError:
            await asyncio.sleep(1.0)
    return await page.content()


class ChallengeGuard:
    """Detects Cloudflare challenges / 403 / 429 and waits for the user to clear them."""

    def __init__(self, session: BrowserSession, capture: NetworkCapture, ui: RunUI, reload_cooldown: float) -> None:
        self.session = session
        self.capture = capture
        self.ui = ui
        self.reload_cooldown = reload_cooldown

    async def blocked_reason(self, status: int | None) -> str | None:
        page = self.session.page
        title = await safe_title(page)
        if any(marker in title.lower() for marker in CHALLENGE_TITLE_MARKERS):
            return f"Cloudflare challenge (page title: “{title}”)"
        try:
            found = await page.evaluate(SECURITY_CHECK_JS)
            if found:
                return f"WTR-LAB security check on page (“{found}”)"
            if await page.locator(CHALLENGE_SELECTORS).count() > 0:
                return "Cloudflare challenge widget on page"
        except PlaywrightError:
            pass
        if status in BLOCK_STATUSES:
            return f"HTTP {status} {'Too Many Requests' if status == 429 else 'Forbidden'}"
        return None

    async def wait_until_clear(self, status: int | None) -> bool:
        """Return ``True`` if we had to wait, ``False`` if the page was never blocked."""
        reason = await self.blocked_reason(status)
        if reason is None:
            return False
        self.ui.challenge_started(reason)
        started = last_reload = time.monotonic()
        doc_status_at_start = self.capture.last_document_status
        while True:
            await asyncio.sleep(CHALLENGE_POLL_SECONDS)
            waited = time.monotonic() - started
            self.ui.set_status("[yellow]Waiting for challenge to clear", f"{waited:,.0f}s")
            current_status = self.capture.last_document_status
            # A plain 403/429 only counts as cleared once a *new* navigation succeeds.
            effective = current_status if current_status != doc_status_at_start or status is None else status
            reason = await self.blocked_reason(effective)
            if reason is None:
                break
            if reason.startswith("HTTP") and self.reload_cooldown > 0 and time.monotonic() - last_reload >= self.reload_cooldown:
                self.ui.log(f"[dim]Reloading after {self.reload_cooldown:.0f}s cool-down…[/dim]")
                last_reload = time.monotonic()
                doc_status_at_start = None
                try:
                    response = await self.session.page.reload(wait_until="domcontentloaded", timeout=60_000)
                    status = response.status if response else status
                except PlaywrightError:
                    pass
        self.ui.challenge_cleared()
        await asyncio.sleep(2.0)
        return True


RENDERED_TEXT_JS = """(selectors) => {
  for (const sel of selectors) {
    const el = document.querySelector(sel);
    if (el && el.innerText && el.innerText.trim().length > 0) return [sel, el.innerText];
  }
  return null;
}"""


async def rendered_chapter_text(page: Page) -> tuple[str, str] | None:
    """Return ``(selector, innerText)`` of the chapter body as the reader sees it."""
    try:
        result = await page.evaluate(RENDERED_TEXT_JS, list(DOM_BLOCK_SELECTORS) + [".reader-content", "[class*='reader-content']"])
    except PlaywrightError:
        return None
    if isinstance(result, list) and len(result) == 2 and all(isinstance(x, str) for x in result):
        return result[0], result[1]
    return None


async def settle_page(page: Page) -> None:
    try:
        await page.wait_for_selector(CONTENT_WAIT_SELECTOR, state="attached", timeout=20_000)
    except PlaywrightTimeoutError:
        pass
    try:
        await page.wait_for_load_state("networkidle", timeout=8_000)
    except PlaywrightTimeoutError:
        pass
    try:
        await page.evaluate("() => window.scrollTo(0, document.body ? document.body.scrollHeight : 0)")
    except PlaywrightError:
        pass
    await asyncio.sleep(1.0)


# --------------------------------------------------------------------------------------
# TOC loading and chapter fetching
# --------------------------------------------------------------------------------------


async def try_open_chapter_list(page: Page) -> None:
    """Click a 'Chapters' / 'Table of Contents' tab if one exists so its list API fires."""
    pattern = re.compile(r"^\s*(chapters?|table of contents|toc)\b", re.I)
    for role in ("tab", "button"):
        locator = page.get_by_role(role, name=pattern)  # type: ignore[arg-type]
        try:
            if await locator.count() > 0:
                await locator.first.click(timeout=3_000)
                try:
                    await page.wait_for_load_state("networkidle", timeout=6_000)
                except PlaywrightTimeoutError:
                    pass
                await asyncio.sleep(1.5)
                return
        except PlaywrightError:
            continue


async def load_toc(
    session: BrowserSession,
    capture: NetworkCapture,
    guard: ChallengeGuard,
    novel_url: str,
    slug: str,
    args: argparse.Namespace,
) -> tuple[NovelInfo, list[ChapterRef]]:
    page = await session.ensure_page(capture)
    capture.begin()
    try:
        response = await page.goto(novel_url, wait_until="domcontentloaded", timeout=args.timeout * 1000)
    except PlaywrightError as exc:
        raise FetchError(f"Could not open novel page: {str(exc).splitlines()[0]}") from exc
    status = response.status if response else None
    if status == 404:
        raise FetchError(f"Novel page returned 404: {novel_url}")
    await guard.wait_until_clear(status)
    try:
        await page.wait_for_load_state("networkidle", timeout=10_000)
    except PlaywrightTimeoutError:
        pass
    await try_open_chapter_list(page)
    await capture.drain()

    soup = BeautifulSoup(await safe_content(page), "lxml")
    embedded = [data for _name, data in embedded_json_sources(soup)]
    sources = embedded + [p.data for p in capture.payloads]
    info, _novel, _parent = extract_novel_info(soup, sources, novel_url, slug)

    entries = json_chapter_list(sources)
    anchors = anchor_chapters(soup, novel_url)
    if info.chapter_count is None:
        known = [n for n, _t, _u in entries] + list(anchors)
        if known:
            info.chapter_count, info.chapter_count_source = max(known), "chapter list"
        else:
            match = re.search(r"(\d[\d,]*)\s+Chapters?\b", soup.get_text(" "), re.I)
            if match:
                info.chapter_count = int(match.group(1).replace(",", ""))
                info.chapter_count_source = "page text"
    refs = assemble_refs(novel_url, args.chapter_url_template, entries, anchors, info.chapter_count)
    return info, refs


async def fetch_chapter(
    session: BrowserSession,
    capture: NetworkCapture,
    guard: ChallengeGuard,
    ref: ChapterRef,
    args: argparse.Namespace,
) -> tuple[ChapterRecord, ExtractionReport]:
    page = await session.ensure_page(capture)
    capture.begin()
    try:
        response = await page.goto(ref.url, wait_until="domcontentloaded", timeout=args.timeout * 1000)
    except PlaywrightTimeoutError as exc:
        raise FetchError(f"navigation timed out after {args.timeout:.0f}s") from exc
    status = response.status if response else None
    if status == 404:
        raise ChapterNotFound(f"HTTP 404 for {ref.url}")
    await guard.wait_until_clear(status)

    requested = CHAPTER_URL_RE.search(urlparse(ref.url).path)
    landed = CHAPTER_URL_RE.search(urlparse(page.url).path)
    if requested and (not landed or int(landed.group(1)) != int(requested.group(1))):
        raise ChapterNotFound(f"redirected to {page.url} (chapter missing, locked or login required?)")

    await settle_page(page)
    await capture.drain()
    if await guard.blocked_reason(None):
        await guard.wait_until_clear(None)
        await settle_page(page)
        await capture.drain()
    record, report = extract_chapter(
        number=ref.number,
        url=ref.url,
        payloads=capture.payloads,
        page_html=await safe_content(page),
        page_title=await safe_title(page),
        prefer=args.source,
        toc_title=ref.title,
        rendered_text=await rendered_chapter_text(page),
    )
    if record is None or not record.paragraphs:
        # A 429 only matters if it cost us this chapter (it may have hit a neighbour prefetch).
        if capture.rate_limited:
            raise RateLimited("site API answered HTTP 429 and no chapter text was found")
        raise FetchError("no chapter text found (run with --debug-network to inspect the page)")
    return record, report


BROWSER_GONE_RE = re.compile(r"has been closed|target closed|connection closed|browser closed|has disconnected|"
                             r"target crashed|session closed|browser was closed|websocket", re.I)


def browser_gone(exc: BaseException) -> bool:
    """True when an error means Chrome itself was closed, crashed or disconnected (not a problem with the page)."""
    return isinstance(exc, SessionError) or bool(BROWSER_GONE_RE.search(str(exc)))


async def recover_browser(session: BrowserSession, ui: Any) -> None:
    """Reconnect to Chrome (restarting it when possible). Waits up to 10 minutes for the user to reopen it."""
    ui.log("↻ Chrome was closed or disconnected — reconnecting…")
    for attempt in range(40):
        try:
            await session.revive()
            ui.log("✓ Reconnected to Chrome — continuing.")
            return
        except (SessionError, PlaywrightError, FetchError) as exc:
            if attempt == 0:
                ui.log(f"↻ Chrome isn't reachable yet ({str(exc).splitlines()[0][:90]}). Start it again — "
                       "the download continues as soon as it's back (checking every 15 s).")
            await ui.countdown(15, "Waiting for Chrome")
    raise FetchError("Chrome didn't come back within 10 minutes")


async def fetch_with_retries(
    session: BrowserSession,
    capture: NetworkCapture,
    guard: ChallengeGuard,
    ref: ChapterRef,
    args: argparse.Namespace,
    ui: RunUI,
) -> ChapterRecord:
    last_error: Exception | None = None
    attempt = 0
    reconnects = 0
    while attempt <= args.retries:
        try:
            ui.set_status(f"Fetching chapter {ref.number}", f"attempt {attempt + 1}/{args.retries + 1}")
            record, _report = await fetch_chapter(session, capture, guard, ref, args)
            return record
        except ChapterNotFound:
            raise
        except (FetchError, PlaywrightError, SessionError) as exc:
            if browser_gone(exc) and reconnects < 5:
                reconnects += 1           # a closed browser doesn't use up this chapter's retries
                await recover_browser(session, ui)
                continue
            last_error = exc
            if attempt >= args.retries:
                break
            attempt += 1
            backoff = args.backoff * (2 ** (attempt - 1)) + random.uniform(0, 1)
            if isinstance(exc, RateLimited):
                backoff = max(backoff, 60.0 * attempt)
            message = str(exc).splitlines()[0][:160]
            ui.log(f"[yellow]  ↻ chapter {ref.number}: {escape(message)} — retrying in {backoff:.0f}s[/yellow]")
            await ui.countdown(backoff, f"[yellow]Retry {attempt}/{args.retries} for chapter {ref.number}")
    raise FetchError(f"failed after {args.retries + 1} attempts: {str(last_error).splitlines()[0] if last_error else '?'}")


# --------------------------------------------------------------------------------------
# Storage and compilation
# --------------------------------------------------------------------------------------


def chapter_paths(chapters_dir: Path, number: int) -> tuple[Path, Path]:
    stem = f"{number:04d}"
    return chapters_dir / f"{stem}.json", chapters_dir / f"{stem}.md"


def chapter_markdown(number: int, title: str, paragraphs: Sequence[str], level: int = 1) -> str:
    return f"{'#' * level} {display_title(number, title)}\n\n" + "\n\n".join(paragraphs) + "\n"


def load_chapter_file(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("paragraphs") or as_int(data.get("chapter_number")) is None:
        return None
    return data


def is_cached(chapters_dir: Path, number: int) -> bool:
    json_path, md_path = chapter_paths(chapters_dir, number)
    data = load_chapter_file(json_path) if json_path.exists() else None
    if data is None:
        return False
    if not md_path.exists():  # repair a missing .md from the JSON without touching the network
        atomic_write_text(md_path, chapter_markdown(number, data.get("title", ""), data["paragraphs"]))
    return True


def save_chapter(chapters_dir: Path, record: ChapterRecord) -> None:
    json_path, md_path = chapter_paths(chapters_dir, record.chapter_number)
    atomic_write_text(json_path, json.dumps(record.to_json(), ensure_ascii=False, indent=2))
    atomic_write_text(md_path, chapter_markdown(record.chapter_number, record.title, record.paragraphs))


def load_cached_chapters(chapters_dir: Path, console: Console) -> list[dict[str, Any]]:
    chapters: list[dict[str, Any]] = []
    for path in sorted(chapters_dir.glob("*.json")):
        data = load_chapter_file(path)
        if data is None:
            console.print(f"[yellow]Skipping unreadable chapter file {path.name}[/yellow]")
            continue
        chapters.append(data)
    chapters.sort(key=lambda c: int(c["chapter_number"]))
    return chapters


def load_metadata(out_dir: Path, novel_url: str, slug: str) -> NovelInfo:
    path = out_dir / "metadata.json"
    if path.exists():
        try:
            return NovelInfo.from_json(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            pass
    return NovelInfo(slug.replace("-", " ").title(), "Unknown", "", None, novel_url, slug, None, "unknown")


def compile_outputs(out_dir: Path, info: NovelInfo, fmt: str, language: str, console: Console) -> list[Path]:
    chapters = load_cached_chapters(out_dir / "chapters", console)
    if not chapters:
        console.print("[yellow]No downloaded chapters to compile.[/yellow]")
        return []
    formats = {"md", "json", "epub"} if fmt == "all" else {fmt}
    written: list[Path] = []
    if "md" in formats:
        header = [f"# {info.title}", "", f"*{info.author}*", "", f"Source: <{info.source_url}>", ""]
        if info.description:
            header += [info.description, ""]
        body = "\n".join(chapter_markdown(int(c["chapter_number"]), c.get("title", ""), c["paragraphs"], level=2) for c in chapters)
        path = out_dir / f"{info.slug}.md"
        atomic_write_text(path, "\n".join(header) + "\n" + body)
        written.append(path)
    if "json" in formats:
        path = out_dir / f"{info.slug}.json"
        atomic_write_text(path, json.dumps({"novel": info.to_json(), "chapters": chapters}, ensure_ascii=False, indent=2))
        written.append(path)
    if "epub" in formats:
        cover = (out_dir / info.cover_file).read_bytes() if info.cover_file and (out_dir / info.cover_file).exists() else None
        meta = EpubMetadata(
            title=info.title, author=info.author, language=language, description=info.description, source_url=info.source_url
        )
        epub_chapters = [EpubChapter(int(c["chapter_number"]), c.get("title", ""), list(c["paragraphs"])) for c in chapters]
        written.append(build_epub(meta, epub_chapters, out_dir / f"{info.slug}.epub", cover=cover))
    return written


async def download_cover(context: BrowserContext, info: NovelInfo, out_dir: Path, ui: RunUI) -> None:
    existing = sorted(out_dir.glob("cover.*"))
    existing = [p for p in existing if not p.name.endswith(".tmp")]
    if existing:
        info.cover_file = existing[0].name
        return
    if not info.cover_url:
        return
    try:
        response = await context.request.get(info.cover_url, timeout=30_000)
        if not response.ok:
            ui.log(f"[yellow]Cover download failed: HTTP {response.status}[/yellow]")
            return
        data = await response.body()
    except PlaywrightError as exc:
        ui.log(f"[yellow]Cover download failed: {escape(str(exc).splitlines()[0])}[/yellow]")
        return
    kind = detect_image_type(data)
    if kind is None:
        ui.log("[yellow]Cover URL did not return a recognised image; skipping cover.[/yellow]")
        return
    path = out_dir / f"cover.{kind[0]}"
    atomic_write_bytes(path, data)
    info.cover_file = path.name


# --------------------------------------------------------------------------------------
# Debug mode
# --------------------------------------------------------------------------------------


async def run_debug_network(
    session: BrowserSession,
    capture: NetworkCapture,
    guard: ChallengeGuard,
    novel_url: str,
    out_dir: Path,
    args: argparse.Namespace,
    ui: RunUI,
) -> int:
    number = args.debug_chapter or args.start or 1
    ref = ChapterRef(number, build_chapter_url(args.chapter_url_template, novel_url, number))
    debug_dir = out_dir / "debug"
    debug_dir.mkdir(parents=True, exist_ok=True)
    ui.set_status(f"Debug: loading chapter {number}")
    ui.log(f"[bold]Debug network capture[/bold] for {escape(ref.url)}")

    page = await session.ensure_page(capture)
    capture.begin()
    response = await page.goto(ref.url, wait_until="domcontentloaded", timeout=args.timeout * 1000)
    await guard.wait_until_clear(response.status if response else None)
    await settle_page(page)
    await capture.drain()
    page_html = await safe_content(page)
    page_title = await safe_title(page)
    atomic_write_text(debug_dir / "page.html", page_html)

    saved = 0
    for index, payload in enumerate(capture.payloads, start=1):
        if re.search(r"/auth/|session", payload.url, re.I):
            continue  # never write login/session data to disk
        name = f"response_{index:02d}.json"
        atomic_write_text(
            debug_dir / name,
            json.dumps(
                {"url": payload.url, "method": payload.method, "status": payload.status,
                 "request_post_data": payload.post_data, "data": redact(payload.data)},
                ensure_ascii=False,
                indent=2,
            ),
        )
        for entry in capture.debug_entries:
            if entry.url == payload.url and entry.saved_as is None and entry.summary and not entry.summary.startswith("("):
                entry.saved_as = name
                break
        saved += 1

    record, report = extract_chapter(
        number, ref.url, capture.payloads, page_html, page_title, args.source, None, await rendered_chapter_text(page)
    )
    ui.__exit__()

    console = ui.console
    table = Table(title=f"fetch/xhr responses ({len(capture.debug_entries)})", show_lines=True, expand=True)
    table.add_column("St", justify="right", no_wrap=True)
    table.add_column("Method/type", no_wrap=True)
    table.add_column("URL", overflow="fold", ratio=2)
    table.add_column("JSON keys (truncated)", overflow="fold", ratio=3)
    table.add_column("Saved", no_wrap=True)
    for entry in capture.debug_entries:
        summary = entry.summary if len(entry.summary) <= 500 else entry.summary[:500] + "…"
        table.add_row(str(entry.status), f"{entry.method} {entry.resource_type}", escape(entry.url), escape(summary), entry.saved_as or "")
    console.print(table)

    for name, data in embedded_json_sources(BeautifulSoup(page_html, "lxml")):
        console.print(f"[bold]{name}[/bold]: {escape(summarize_json(data, max_depth=4)[:800])}")

    def show(label: str, cands: Sequence[ParagraphCandidate]) -> None:
        if not cands:
            console.print(f"[bold]{label}[/bold]: [dim]none[/dim]")
            return
        console.print(f"[bold]{label}[/bold]:")
        for cand in cands[:5]:
            preview = cand.paragraphs[0][:100] if cand.paragraphs else ""
            flag = " [red](glossary placeholders)[/red]" if cand.has_placeholders else ""
            console.print(
                f"  • {escape(cand.origin[:90])} → [cyan]{escape(cand.path)}[/cyan]: "
                f"{len(cand.paragraphs)} paragraphs, {cand.chars:,} chars{flag}\n    “{escape(preview)}”"
            )

    show("API paragraph candidates", report.api_candidates)
    if report.skipped_payloads:
        console.print(f"[dim]Skipped {len(report.skipped_payloads)} payload(s) that belong to other chapters.[/dim]")
    show("Embedded Next.js candidates", report.embedded)
    show("DOM result", [report.dom] if report.dom else [])
    if record and report.chosen:
        console.print(
            Panel(
                f"Source: [bold]{record.source}[/bold] ({escape(report.chosen.path)})\n"
                f"Title: {escape(record.title)} [dim](from {report.title_source})[/dim]\n"
                f"Paragraphs: {len(record.paragraphs)} • Characters: {len(record.raw_text):,}\n\n"
                + "\n".join(escape(p[:160]) for p in record.paragraphs[:3]),
                title="Would save",
                border_style="green",
            )
        )
    else:
        console.print(Panel("No usable chapter text found. Inspect the saved responses and page.html.", border_style="red"))
    console.print(f"Saved page.html and {saved} JSON response(s) to [bold]{escape(str(debug_dir))}[/bold]")
    return 0 if record else 1


# --------------------------------------------------------------------------------------
# Main flow
# --------------------------------------------------------------------------------------


def compute_delay(args: argparse.Namespace) -> float:
    return max(args.min_delay, args.delay + random.uniform(-args.jitter, args.jitter))


def select_targets(refs: list[ChapterRef], args: argparse.Namespace, novel_url: str) -> list[ChapterRef]:
    by_number = {r.number: r for r in refs}
    start = args.start or 1
    end = args.end or (max(by_number) if by_number else 0)
    for number in range(start, end + 1):  # an explicit --end beyond the detected count is honoured
        by_number.setdefault(number, ChapterRef(number, build_chapter_url(args.chapter_url_template, novel_url, number)))
    return [by_number[n] for n in sorted(by_number) if start <= n <= end]


async def run(args: argparse.Namespace, console: Console) -> int:
    novel_url = normalize_novel_url(args.url)
    slug = slug_from_url(novel_url)
    out_dir = Path(args.output_dir or Path("downloads") / slug).expanduser()
    chapters_dir = out_dir / "chapters"
    chapters_dir.mkdir(parents=True, exist_ok=True)

    if args.compile_only:
        info = load_metadata(out_dir, novel_url, slug)
        for path in compile_outputs(out_dir, info, args.format, args.language, console):
            console.print(f"[green]✓[/green] {path}")
        return 0

    if args.headless:
        console.print("[yellow]Headless mode requested: Cloudflare usually blocks headless browsers.[/yellow]")
    if args.min_delay < 30.0:
        console.print(f"[yellow]Minimum delay lowered to {args.min_delay:.1f}s — please be gentle with the site.[/yellow]")

    failed: list[tuple[int, str]] = []
    from .awake import keep_awake

    with keep_awake:
        return await _run_download(args, console, novel_url, slug, out_dir, chapters_dir, failed)


async def _run_download(args: argparse.Namespace, console: Console, novel_url: str, slug: str, out_dir: Path,
                        chapters_dir: Path, failed: list[tuple[int, str]]) -> int:
    downloaded = skipped = 0
    async with async_playwright() as pw:
        try:
            session = await open_session(pw, args)
        except SessionError as exc:
            console.print(Panel(escape(str(exc)), title="Browser connection failed", border_style="red"))
            return 2
        capture = NetworkCapture(urlparse(novel_url).hostname or "wtr-lab.com")
        capture.attach(session.page)
        mode = f"CDP {args.cdp_url}" if session.mode == "cdp" else f"profile {args.profile_dir}"
        console.print(f"[bold]Browser:[/bold] {escape(mode)}   [bold]Output:[/bold] {escape(str(out_dir))}")
        try:
            with RunUI(console) as ui:
                guard = ChallengeGuard(session, capture, ui, args.reload_cooldown)
                if args.debug_network:
                    return await run_debug_network(session, capture, guard, novel_url, out_dir, args, ui)

                ui.set_status("Loading table of contents…")
                try:
                    info, refs = await load_toc(session, capture, guard, novel_url, slug, args)
                except FetchError as exc:
                    if not args.end:
                        ui.log(f"[red]Could not read the novel page: {escape(str(exc))}[/red]")
                        return 2
                    ui.log(f"[yellow]Could not read the novel page ({escape(str(exc))}); using --start/--end.[/yellow]")
                    info, refs = load_metadata(out_dir, novel_url, slug), []
                await download_cover(session.context, info, out_dir, ui)
                atomic_write_text(out_dir / "metadata.json", json.dumps(info.to_json(), ensure_ascii=False, indent=2))
                atomic_write_text(
                    out_dir / "toc.json",
                    json.dumps([asdict(r) for r in refs], ensure_ascii=False, indent=2),
                )
                ui.log(
                    f"[bold]{escape(info.title)}[/bold] by {escape(info.author)} — "
                    f"{info.chapter_count or len(refs) or '?'} chapters detected ({info.chapter_count_source})"
                    + (f", cover: {info.cover_file}" if info.cover_file else "")
                )

                targets = select_targets(refs, args, novel_url)
                if not targets:
                    ui.log("[red]No chapters found. Pass --end N to set the range manually, or run --debug-network.[/red]")
                    return 2
                ui.set_total(len(targets))
                ui.log(f"Chapters {targets[0].number}–{targets[-1].number} ({len(targets)} total); "
                       f"delay {args.delay:.0f}s ±{args.jitter:.0f}s (min {args.min_delay:.0f}s)")

                fetched_any = False
                for index, ref in enumerate(targets, start=1):
                    progress_info = f"{index}/{len(targets)}" + (f" • {len(failed)} failed" if failed else "")
                    if not args.overwrite and is_cached(chapters_dir, ref.number):
                        skipped += 1
                        ui.advance(progress_info)
                        continue
                    if fetched_any:
                        await ui.countdown(compute_delay(args), f"Next: chapter {ref.number}")
                    fetched_any = True
                    try:
                        record = await fetch_with_retries(session, capture, guard, ref, args, ui)
                    except FetchError as exc:
                        failed.append((ref.number, str(exc)))
                        ui.log(f"[red]✗ {ref.number:04d}: {escape(str(exc))}[/red]")
                    else:
                        save_chapter(chapters_dir, record)
                        downloaded += 1
                        ui.log(
                            f"[green]✓[/green] {ref.number:04d} {escape(display_title(ref.number, record.title))} "
                            f"[dim]({len(record.paragraphs)} ¶, {len(record.raw_text):,} chars, {record.source})[/dim]"
                        )
                    ui.advance(f"{index}/{len(targets)}" + (f" • {len(failed)} failed" if failed else ""))
                ui.set_status("[green]Done", "")
        finally:
            await session.close()

    console.print(f"\nDownloaded {downloaded}, skipped {skipped} cached, failed {len(failed)}.")
    if failed:
        atomic_write_text(out_dir / "failed.json", json.dumps([{"chapter": n, "error": e} for n, e in failed], indent=2))
        console.print(f"[yellow]Failed chapters listed in {out_dir / 'failed.json'} — re-run the same command to retry them.[/yellow]")
    elif (out_dir / "failed.json").exists():
        (out_dir / "failed.json").unlink()

    info = load_metadata(out_dir, novel_url, slug)
    for path in compile_outputs(out_dir, info, args.format, args.language, console):
        console.print(f"[green]✓[/green] {path}")
    return 1 if failed else 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m gleaner.core",
        description="Download a WTR-LAB novel for personal offline reading (Markdown, JSON, EPUB).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--url", required=True, help="WTR-LAB novel main/TOC page URL")
    conn = parser.add_argument_group("browser connection")
    conn.add_argument("--cdp-url", default=DEFAULT_CDP_URL, help="attach to a running Chrome/Edge (default mode)")
    conn.add_argument("--profile-dir", default=None, help="launch a headed persistent profile instead of using CDP")
    conn.add_argument("--channel", default=None, choices=["chrome", "chrome-beta", "msedge", "msedge-beta"],
                      help="with --profile-dir: use an installed Chrome/Edge instead of Playwright's Chromium")
    conn.add_argument("--headless", action="store_true", help="with --profile-dir: run headless (NOT recommended; Cloudflare blocks it)")

    rng = parser.add_argument_group("range and pacing")
    rng.add_argument("--start", type=int, default=None, help="first chapter number (default: 1)")
    rng.add_argument("--end", type=int, default=None, help="last chapter number (default: last detected)")
    rng.add_argument("--delay", type=float, default=30.0, help="seconds between chapter fetches")
    rng.add_argument("--jitter", type=float, default=2.0, help="random ± seconds added to --delay")
    rng.add_argument("--min-delay", type=float, default=30.0, help="hard floor for the delay")
    rng.add_argument("--retries", type=int, default=3, help="retries per chapter (exponential backoff)")
    rng.add_argument("--backoff", type=float, default=10.0, help="base backoff seconds (doubles each retry)")
    rng.add_argument("--timeout", type=float, default=60.0, help="page navigation timeout in seconds")
    rng.add_argument("--reload-cooldown", type=float, default=120.0,
                     help="while blocked by a plain 403/429, reload the page this often (0 = never)")

    out = parser.add_argument_group("output")
    out.add_argument("--output-dir", default=None, help="output folder (default: ./downloads/<novel-slug>)")
    out.add_argument("--format", default="all", choices=["md", "json", "epub", "all"], help="compiled output format")
    out.add_argument("--overwrite", action="store_true", help="re-download chapters that already exist on disk")
    out.add_argument("--compile-only", action="store_true", help="skip downloading; rebuild outputs from saved chapters")
    out.add_argument("--language", default="en", help="EPUB language code")

    parsing = parser.add_argument_group("parsing")
    parsing.add_argument("--source", default="auto", choices=["auto", "api", "dom"],
                         help="preferred text source (auto = clean API JSON, else rendered DOM, else Next.js data)")
    parsing.add_argument("--chapter-url-template", default="{novel_url}/chapter-{n}",
                         help="chapter URL pattern used when the TOC doesn't link a chapter directly")
    parsing.add_argument("--debug-network", action="store_true",
                         help="load one chapter, log fetch/xhr URLs + JSON keys, save dumps, and exit")
    parsing.add_argument("--debug-chapter", type=int, default=None, help="chapter used by --debug-network (default: --start or 1)")

    args = parser.parse_args(argv)
    if args.start is not None and args.start < 1:
        parser.error("--start must be >= 1")
    if args.end is not None and args.end < (args.start or 1):
        parser.error("--end must be >= --start")
    for name in ("delay", "jitter", "min_delay", "backoff", "reload_cooldown"):
        if getattr(args, name) < 0:
            parser.error(f"--{name.replace('_', '-')} must be >= 0")
    if args.retries < 0:
        parser.error("--retries must be >= 0")
    if args.timeout <= 0:
        parser.error("--timeout must be > 0")
    if "{n}" not in args.chapter_url_template:
        parser.error("--chapter-url-template must contain {n}")
    if args.headless and not args.profile_dir:
        parser.error("--headless only applies with --profile-dir")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    console = Console()
    try:
        return asyncio.run(run(args, console))
    except KeyboardInterrupt:
        console.print("\n[yellow]Interrupted. Saved chapters are kept — re-run the same command to resume.[/yellow]")
        return 130


if __name__ == "__main__":
    sys.exit(main())
