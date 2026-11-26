"""Books & serials: the WTR-LAB adapter plus a generic adapter that works on most novel/serial sites."""

from __future__ import annotations

import asyncio
import random
import re
import time
from dataclasses import asdict, dataclass, field
from types import SimpleNamespace
from typing import Any
from urllib.parse import urljoin, urlparse

from playwright.async_api import Error as PlaywrightError

from .. import core
from ..core import ChapterNotFound, ChapterRef, FetchError, RateLimited
from ..exports import export_item
from ..htmlkit import paragraphs_to_html
from ..jobs import JobContext
from ..library import Item, Library
from ..pagekit import PageSession, find_next_link, looks_blocked, normalize_link, same_site

WTR_HOST_RE = re.compile(r"(^|\.)wtr-lab\.com$", re.I)
CHAPTER_WORD_RE = re.compile(r"(chapter|chap\.|\bch\.?\s*\d|episode|\bep\.?\s*\d|\bpart\s*\d|第.{0,8}[章话話回节]|"
                             r"\bvol(ume)?\.?\s*\d|^\s*\d+\s*[:.\-–]\s*\S)", re.I)
URL_CHAPTER_RE = re.compile(r"chapter|chap|episode|/ch[-_]?\d|/c\d|/\d+\.html?$", re.I)
NUM_IN_TEXT_RE = re.compile(r"(?:chapter|chap\.?|ch\.?|episode|ep\.?|part|第)\s*(\d+)", re.I)
CHAPTER_HEADING_JS = """() => {
  for (const el of document.querySelectorAll('h1, h2, h3, .chapter-title, [class*="chapter-title"], [class*="chapter-name"]')) {
    const t = (el.innerText || '').trim();
    if (t && t.length < 200 && /chapter|chap|episode|第|\\bch\\.?\\s*\\d/i.test(t)) return t;
  }
  return null;
}"""
MAX_FOLLOW = 3000
PLAN_CACHE: dict[str, tuple[float, "BookPlan"]] = {}   # preview results reused by the download job (15 min)


@dataclass
class BookPlan:
    title: str
    source_url: str
    adapter: str                       # "wtr" | "generic"
    mode: str                          # "toc" | "follow"
    refs: list[dict[str, Any]] = field(default_factory=list)   # [{n, url, title}]
    author: str = ""
    description: str = ""
    cover_url: str | None = None
    notes: str = ""


def is_wtr(url: str) -> bool:
    return bool(WTR_HOST_RE.search(urlparse(url).hostname or ""))


def canonical_book_url(url: str) -> str:
    return core.normalize_novel_url(url) if is_wtr(url) else normalize_link(url)


# --------------------------------------------------------------------------------------- analysis


def _link_pattern(href: str) -> str:
    parsed = urlparse(href)
    pattern = re.sub(r"\d+", "{n}", parsed.path.rstrip("/"))
    if parsed.query:
        pattern += "?" + re.sub(r"\d+", "{n}", parsed.query)
    return pattern


def detect_chapter_list(links: list[dict[str, Any]], page_url: str) -> list[tuple[str, str]]:
    """Find the largest group of same-shaped, chapter-like links. Returns ``[(url, text)]`` in reading order."""
    groups: dict[str, dict[str, str]] = {}
    for link in links:
        href = normalize_link(link["href"])
        if link.get("chrome") or not same_site(href, page_url):
            continue
        parsed = urlparse(href)
        if not re.search(r"\d", parsed.path + parsed.query):
            continue
        groups.setdefault(_link_pattern(href), {}).setdefault(href, link.get("text", ""))
    best: list[tuple[str, str]] = []
    best_score = 0.0
    for pattern, entries in groups.items():
        if len(entries) < 3:
            continue
        keyword = sum(1 for h, t in entries.items() if CHAPTER_WORD_RE.search(t) or URL_CHAPTER_RE.search(h)) / len(entries)
        if keyword < 0.5 and len(entries) < 15:
            continue
        if re.search(r"page|tag|categor|author|genre|comment|reply|user|profile", pattern, re.I) and keyword < 0.5:
            continue
        score = len(entries) * (1 + keyword)
        if score > best_score:
            best, best_score = list(entries.items()), score
    return order_chapters(best)


def order_chapters(best: list[tuple[str, str]]) -> list[tuple[str, str]]:
    if not best:
        return []
    # Order: by the chapter number in the link text/URL if it's consistent, else document order (reversed if descending).
    numbers: list[int | None] = []
    for href, text in best:
        match = NUM_IN_TEXT_RE.search(text) or re.search(r"(\d+)(?!.*\d)", urlparse(href).path)
        numbers.append(int(match.group(1)) if match else None)
    known = [n for n in numbers if n is not None]
    if len(known) == len(best) and len(set(known)) == len(known):
        return [entry for _n, entry in sorted(zip(numbers, best), key=lambda pair: pair[0])]  # type: ignore[arg-type,return-value]
    if len(known) >= 2 and known[0] > known[-1]:
        return list(reversed(best))
    return best


async def analyze(ps: PageSession, url: str) -> BookPlan:
    if is_wtr(url):
        novel_url = core.normalize_novel_url(url)
        args = SimpleNamespace(timeout=60.0, chapter_url_template="{novel_url}/chapter-{n}", source="auto")
        info, refs = await core.load_toc(ps.session, ps.capture, ps.guard, novel_url, core.slug_from_url(novel_url), args)
        return BookPlan(title=info.title, source_url=novel_url, adapter="wtr", mode="toc",
                        refs=[{"n": r.number, "url": r.url, "title": r.title} for r in refs],
                        author=info.author, description=info.description, cover_url=info.cover_url,
                        notes=f"{len(refs)} chapters ({info.chapter_count_source})")

    await ps.goto(url)
    meta = await ps.meta()
    links = await ps.links()
    chapters = detect_chapter_list(links, url)
    title = core.clean_title(meta.get("title") or meta.get("docTitle") or "") or urlparse(url).hostname or "Untitled"
    cover = urljoin(url, meta["image"]) if meta.get("image") else None
    plan = BookPlan(title=title, source_url=normalize_link(url), adapter="generic", mode="toc",
                    author=(meta.get("author") or "").strip(), description=(meta.get("description") or "").strip(),
                    cover_url=cover)
    if not chapters:
        plan.mode = "follow"
        heading = None
        try:
            heading = await ps.page.evaluate(CHAPTER_HEADING_JS)
        except PlaywrightError:
            pass
        plan.refs = [{"n": 1, "url": normalize_link(url), "title": heading}]
        plan.notes = "No chapter list found — Gleaner will start here and follow the “Next” links."
        return plan

    # Follow table-of-contents pagination (e.g. ?page=2), politely.
    seen_pages = {normalize_link(url)}
    chapter_pattern = _link_pattern(chapters[0][0])
    known = {href for href, _ in chapters}
    for _ in range(60):
        next_toc = None
        for link in links:
            href = normalize_link(link["href"])
            if href in seen_pages or href in known or not same_site(href, url):
                continue
            is_next = "next" in link.get("rel", "").split() or re.match(r"^\s*(next|›|»|>|>>|next\s*page)\s*$", link.get("text", ""), re.I)
            if is_next and _link_pattern(href) != chapter_pattern:
                next_toc = href
                break
        if not next_toc:
            break
        seen_pages.add(next_toc)
        await asyncio.sleep(3 + random.random())
        try:
            await ps.goto(next_toc)
        except FetchError:
            break
        links = await ps.links()
        more = [(h, t) for h, t in detect_chapter_list(links, next_toc) if h not in known and _link_pattern(h) == chapter_pattern]
        if not more:
            break
        chapters.extend(more)
        known.update(h for h, _ in more)
    chapters = order_chapters(chapters)
    plan.refs = [{"n": i, "url": href, "title": (text or None) if len(text) <= 150 else None}
                 for i, (href, text) in enumerate(chapters, start=1)]
    plan.notes = f"{len(plan.refs)} chapters found on the contents page" + (f" ({len(seen_pages)} pages)" if len(seen_pages) > 1 else "")
    return plan


# --------------------------------------------------------------------------------------- fetching


async def fetch_generic(ps: PageSession, url: str, number: int, toc_title: str | None) -> tuple[dict[str, Any], str | None]:
    await ps.goto(url)
    links = await ps.links()
    next_url = find_next_link(links, url)
    readable = await ps.readable()
    selected = await ps.selector_text()
    choice: tuple[list[str], str] | None = None
    if readable and selected:
        sel_chars = sum(len(p) for p in selected[1])
        read_chars = sum(len(p) for p in readable.paragraphs)
        choice = (selected[1], paragraphs_to_html(selected[1])) if sel_chars > read_chars * 1.3 else (readable.paragraphs, readable.html)
    elif readable:
        choice = (readable.paragraphs, readable.html)
    elif selected:
        choice = (selected[1], paragraphs_to_html(selected[1]))
    if choice is None or sum(len(p) for p in choice[0]) < 100:
        raise FetchError("no readable text found on the page")
    paragraphs, html = choice
    if looks_blocked(paragraphs):
        raise FetchError("the page showed a security check instead of the chapter")
    heading = None
    try:
        heading = await ps.page.evaluate(CHAPTER_HEADING_JS)
    except PlaywrightError:
        pass
    title = heading or toc_title or (readable.title if readable else "") or core.clean_title(await ps.title())
    if paragraphs and paragraphs[0].strip().lstrip("#").strip().lower() == (title or "").lower():
        paragraphs = paragraphs[1:]
    return {"title": title or f"Chapter {number}", "url": url, "paragraphs": paragraphs, "html": html, "source": "generic"}, next_url


async def fetch_wtr(ps: PageSession, ref: dict[str, Any]) -> dict[str, Any]:
    args = SimpleNamespace(timeout=60.0, source="auto")
    record, _report = await core.fetch_chapter(ps.session, ps.capture, ps.guard,
                                               ChapterRef(ref["n"], ref["url"], ref.get("title")), args)
    return {"title": record.title, "url": record.url, "paragraphs": record.paragraphs, "source": record.source}


async def with_retries(ctx: JobContext, label: str, attempt_fn: Any, session: Any = None) -> Any:
    """Run ``attempt_fn`` with retries. If Chrome itself was closed, reconnect first without using up a retry."""
    retries = int(ctx.settings.get("retries", 3))
    last: Exception | None = None
    attempt = 0
    reconnects = 0
    while attempt <= retries:
        try:
            return await attempt_fn()
        except ChapterNotFound:
            raise
        except (FetchError, PlaywrightError, core.SessionError) as exc:
            if session is not None and core.browser_gone(exc) and reconnects < 5:
                reconnects += 1
                await core.recover_browser(session, ctx.ui)
                continue
            if isinstance(exc, core.SessionError):
                raise FetchError(str(exc)) from exc
            last = exc
            if attempt >= retries:
                break
            wait = 10.0 * (2 ** attempt) + random.random()
            attempt += 1
            if isinstance(exc, RateLimited):
                wait = max(wait, 60.0 * attempt)
            ctx.ui.log(f"↻ {label}: {str(exc).splitlines()[0][:140]} — retrying in {wait:.0f}s", "warn")
            await ctx.ui.countdown(wait, f"Retrying {label}")
    raise FetchError(f"{str(last).splitlines()[0] if last else 'failed'} (after {retries + 1} tries)")


# --------------------------------------------------------------------------------------- runner


async def save_cover(ps: PageSession, library: Library, item: Item, url: str | None) -> None:
    if not url or item.cover_file:
        return
    try:
        response = await ps.session.context.request.get(url, timeout=30_000)
        data = await response.body() if response.ok else b""
    except PlaywrightError:
        return
    kind = core.detect_image_type(data)
    if not kind:
        return
    path = library.item_dir(item.id) / f"cover.{kind[0]}"
    path.write_bytes(data)
    item.cover_file = path.name


def plan_to_item(library: Library, plan: BookPlan, item: Item | None) -> Item:
    if item is None:
        item = library.new_item("book", plan.title, plan.source_url, author=plan.author, description=plan.description,
                                site=urlparse(plan.source_url).hostname or "")
    item.title = item.title if item.data.get("custom_title") else plan.title
    item.author = plan.author or item.author
    item.description = plan.description or item.description
    old_refs = {r["n"]: r for r in item.data.get("refs", [])}
    for ref in plan.refs:
        old_refs[ref["n"]] = {**old_refs.get(ref["n"], {}), **{k: v for k, v in ref.items() if v is not None}}
    item.data.update(adapter=plan.adapter, mode=plan.mode, refs=[old_refs[n] for n in sorted(old_refs)],
                     total=max(old_refs) if old_refs else 0, cover_url=plan.cover_url, notes=plan.notes)
    return item


async def run_book(ctx: JobContext) -> None:
    params = ctx.job.params
    library = ctx.library
    url = params["url"].strip()
    item: Item | None = library.get(params["item_id"]) if params.get("item_id") else library.find_by_source("book", canonical_book_url(url))
    if item is not None:
        url = item.source_url or url
    session = await ctx.browser.ensure()
    ps = PageSession(session, ctx.ui)

    if item is None or params.get("refresh", True) or not item.data.get("refs"):
        ctx.ui.set_status("Reading the table of contents…")
        cached = PLAN_CACHE.get(canonical_book_url(url))
        if cached and time.time() - cached[0] < 900:
            plan = cached[1]
        else:
            plan = await with_retries(ctx, "contents page", lambda: analyze(ps, url), session=ps.session)
        item = plan_to_item(library, plan, item)
        await save_cover(ps, library, item, plan.cover_url)
        library.save(item)
        ctx.ui.log(f"✓ {item.title}: {plan.notes}")
    if "follow_updates" in params:
        item.data["follow_updates"] = bool(params["follow_updates"])
        library.save(item)
    ctx.job.item_id = item.id
    ctx.job.title = item.title
    adapter, mode = item.data.get("adapter", "generic"), item.data.get("mode", "toc")
    overwrite = bool(params.get("overwrite"))
    start = int(params.get("start") or 1)
    end = int(params["end"]) if params.get("end") else None

    async def fetch_one(ref: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
        if adapter == "wtr":
            return await fetch_wtr(ps, ref), None
        return await fetch_generic(ps, ref["url"], ref["n"], ref.get("title"))

    if mode == "toc":
        refs = item.data["refs"]
        by_n = {r["n"]: r for r in refs}
        last = end or (max(by_n) if by_n else 0)
        if adapter == "wtr" and end and end > max(by_n, default=0):
            for n in range(max(by_n, default=0) + 1, end + 1):
                by_n[n] = {"n": n, "url": f"{item.source_url}/chapter-{n}", "title": None}
        targets = [by_n[n] for n in sorted(by_n) if start <= n <= last]
        labels = [str(r["n"]) for r in targets]
        states = {str(r["n"]): "skip" for r in targets if not overwrite and library.has_chapter(item.id, r["n"])}
        ctx.ui.set_units(labels, states)
        ctx.job.done = len(states)
        failed_refs: list[dict[str, Any]] = []

        async def get(ref: dict[str, Any]) -> bool:
            label = str(ref["n"])
            await ctx.pace("book", f"Next: chapter {ref['n']}")
            ctx.ui.unit(label, "active")
            ctx.ui.set_status(f"Downloading chapter {ref['n']}")
            try:
                data, _ = await with_retries(ctx, f"chapter {ref['n']}", lambda ref=ref: fetch_one(ref), session=ps.session)
            except FetchError as exc:
                ctx.ui.unit(label, "fail")
                ctx.ui.log(f"✗ Chapter {ref['n']}: {exc}", "error")
                return False
            library.write_chapter(item.id, ref["n"], data)
            ctx.ui.unit(label, "ok")
            ctx.ui.log(f"✓ {data['title']} — {sum(len(p) for p in data['paragraphs']):,} characters")
            return True

        for ref in targets:
            if str(ref["n"]) in states:
                continue
            if not await get(ref):
                failed_refs.append(ref)
        if failed_refs and len(failed_refs) < len(targets):
            ctx.ui.log(f"↻ Giving the {len(failed_refs)} chapter(s) that failed one more try…")
            for ref in failed_refs:
                await get(ref)
    else:  # follow "Next" links
        numbers = library.chapter_numbers(item.id)
        refs = {r["n"]: r for r in item.data.get("refs", [])}
        if numbers and not overwrite:
            n = max(numbers) + 1
            url_now = item.data.get("next_url")
            if not url_now:
                ctx.ui.log("Everything available has been downloaded already — no newer chapter link was found last time.")
                return
        else:
            n, url_now = start if start > 1 and start in refs else 1, refs.get(start, refs.get(1, {"url": url}))["url"]
        labels: list[str] = []
        ctx.ui.set_units(labels)
        while url_now and n <= MAX_FOLLOW and (end is None or n <= end):
            await ctx.pace("book", f"Next: chapter {n}")
            labels.append(str(n))
            ctx.ui.set_units(labels, dict(ctx.job.unit_state))
            ctx.ui.unit(str(n), "active")
            try:
                data, next_url = await with_retries(ctx, f"chapter {n}",
                                                    lambda u=url_now, k=n: fetch_generic(ps, u, k, None), session=ps.session)
            except FetchError as exc:
                ctx.ui.unit(str(n), "fail")
                ctx.ui.log(f"✗ Chapter {n}: {exc}", "error")
                break
            library.write_chapter(item.id, n, data)
            refs[n] = {"n": n, "url": url_now, "title": data["title"]}
            ctx.ui.unit(str(n), "ok")
            ctx.ui.log(f"✓ {data['title']}")
            item.data.update(refs=[refs[k] for k in sorted(refs)], next_url=next_url, total=max(refs))
            library.save(item)
            if not next_url or normalize_link(next_url) == normalize_link(url_now):
                ctx.ui.log("Reached the last chapter (no “Next” link).")
                break
            url_now, n = next_url, n + 1

    item = library.get(item.id)
    item.data["words"] = sum(len(" ".join(c.get("paragraphs", [])).split()) for c in library.iter_chapters(item.id))
    item.data["new_available"] = 0
    library.save(item)
    for fmt in params.get("formats") or ["epub"]:
        try:
            path = await asyncio.to_thread(export_item, library, item.id, fmt)
            ctx.ui.log(f"✓ Built {path.name}")
        except Exception as exc:  # noqa: BLE001
            ctx.ui.log(f"✗ Couldn't build {fmt}: {exc}", "error")
    ctx.job.result = f"{ctx.job.done} chapters ready" + (f", {ctx.job.failed} failed — run again to retry" if ctx.job.failed else "")


def plan_dict(plan: BookPlan) -> dict[str, Any]:
    data = asdict(plan)
    data["total"] = len(plan.refs)
    data["sample"] = plan.refs[:5] + (plan.refs[-3:] if len(plan.refs) > 8 else [])
    data.pop("refs")
    return data
