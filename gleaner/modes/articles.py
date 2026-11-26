"""Articles & news: save single articles, or turn an RSS/Atom feed into a digest e-book."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from ..core import FetchError, clean_title
from ..exports import export_item
from ..feeds import looks_like_feed, parse_feed
from ..htmlkit import html_to_paragraphs, sanitize_html
from ..jobs import JobContext
from ..library import Item
from ..pagekit import PageSession, looks_blocked, normalize_link
from .book import save_cover, with_retries

MIN_FEED_CONTENT_CHARS = 600


async def fetch_text(ctx: JobContext, url: str) -> str | None:
    """Fetch a URL with plain HTTP and return the text if it's an RSS/Atom feed, else None."""
    client = await ctx.http()
    try:
        response = await client.get(url)
    except Exception:  # noqa: BLE001 - network errors just mean "not a feed we can read directly"
        return None
    if response.status_code >= 400:
        return None
    text = response.text
    return text if looks_like_feed(text) else None


async def read_article(ps: PageSession, url: str) -> dict[str, Any]:
    await ps.goto(url)
    await ps.scroll_through(6)
    readable = await ps.readable()
    if readable is None or sum(len(p) for p in readable.paragraphs) < 200:
        raise FetchError("couldn't find an article on that page")
    if looks_blocked(readable.paragraphs):
        raise FetchError("the page showed a security check instead of the article")
    meta = await ps.meta()
    return {"title": clean_title(readable.title or meta.get("title") or "") or url, "url": normalize_link(ps.page.url),
            "paragraphs": readable.paragraphs, "html": readable.html, "byline": readable.byline,
            "site": readable.site_name or meta.get("siteName") or urlparse(url).hostname, "image": meta.get("image"),
            "excerpt": readable.excerpt}


async def run_articles(ctx: JobContext) -> None:
    params = ctx.job.params
    library = ctx.library
    urls: list[str] = [u.strip() for u in (params.get("urls") or [params.get("url", "")]) if u and u.strip()]
    limit = int(params.get("limit") or 10)
    item: Item | None = library.get(params["item_id"]) if params.get("item_id") else None

    feed_text = await fetch_text(ctx, urls[0]) if len(urls) == 1 else None
    entries: list[dict[str, Any]] = []
    if feed_text:
        feed = parse_feed(feed_text)
        if item is None:
            item = library.find_by_source("articles", urls[0]) or library.new_item(
                "articles", feed.title or "News digest", urls[0], description=feed.description,
                site=urlparse(feed.link or urls[0]).hostname or "")
        seen = set(item.data.get("seen", []))
        fresh = [e for e in sorted(feed.entries, key=lambda e: -e.timestamp) if e.guid not in seen][:limit]
        entries = [{"url": e.link, "title": e.title, "guid": e.guid, "content": e.content_html, "published": e.published}
                   for e in fresh]
        item.data.update(feed=True, follow_updates=item.data.get("follow_updates", False))
        if not entries:
            ctx.ui.log("No new articles in this feed since last time.")
    else:
        if item is None:
            title = "Saved article" if len(urls) == 1 else f"Reading list ({len(urls)} articles)"
            item = library.find_by_source("articles", urls[0]) if len(urls) == 1 else None
            item = item or library.new_item("articles", title, urls[0], site=urlparse(urls[0]).hostname or "")
        entries = [{"url": u, "title": None, "guid": u, "content": ""} for u in urls]
    if "follow_updates" in params:
        item.data["follow_updates"] = bool(params["follow_updates"])
    library.save(item)
    ctx.job.item_id, ctx.job.title = item.id, item.title

    labels = [str(i) for i in range(1, len(entries) + 1)]
    ctx.ui.set_units(labels)
    next_number = max(library.chapter_numbers(item.id), default=0) + 1
    session = None
    ps: PageSession | None = None
    for index, entry in enumerate(entries, start=1):
        label = str(index)
        ctx.ui.unit(label, "active")
        data: dict[str, Any] | None = None
        if entry.get("content") and len(entry["content"]) >= MIN_FEED_CONTENT_CHARS:
            html = sanitize_html(entry["content"], entry["url"])
            data = {"title": entry["title"], "url": entry["url"], "paragraphs": html_to_paragraphs(html), "html": html}
        else:
            if ps is None:
                session = await ctx.browser.ensure()
                ps = PageSession(session, ctx.ui)
            await ctx.pace("articles", f"Next article ({index}/{len(entries)})")
            try:
                data = await with_retries(ctx, f"article {index}", lambda u=entry["url"]: read_article(ps, u), session=ps.session)  # type: ignore[arg-type]
            except FetchError as exc:
                ctx.ui.unit(label, "fail")
                ctx.ui.log(f"✗ {entry['url']}: {exc}", "error")
                continue
            if len(entries) == 1 and item.title == "Saved article":
                item.title = data["title"]
                item.author = data.get("byline") or ""
                item.site = data.get("site") or item.site
                item.description = data.get("excerpt") or ""
                if data.get("image"):
                    await save_cover(ps, library, item, data["image"])
        library.write_chapter(item.id, next_number, data)
        next_number += 1
        item.data.setdefault("seen", []).append(entry["guid"])
        item.data["seen"] = item.data["seen"][-2000:]
        library.save(item)
        ctx.ui.unit(label, "ok")
        ctx.ui.log(f"✓ {data['title']}")

    if item.data.get("feed") and entries:
        item.data.setdefault("digests", []).append({"date": datetime.now().isoformat(timespec="minutes"), "count": len(entries)})
    item.data["words"] = sum(len(" ".join(c.get("paragraphs", [])).split()) for c in library.iter_chapters(item.id))
    item.data["new_available"] = 0
    item.data["checked_at"] = time.time()
    library.save(item)
    if library.chapter_numbers(item.id):
        for fmt in params.get("formats") or ["epub"]:
            path = await asyncio.to_thread(export_item, library, item.id, fmt)
            ctx.ui.log(f"✓ Built {path.name}")
    ctx.job.result = f"{ctx.job.done} article(s) saved"
