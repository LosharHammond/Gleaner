"""Podcasts: subscribe to an RSS feed and download episodes (openly published enclosures)."""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlparse

import httpx

from ..feeds import Feed, parse_feed
from ..filekit import classify, file_id, filename_for
from ..jobs import USER_AGENT, JobContext
from ..library import Item, Library, safe_filename
from .files import run_download_files


async def search_podcasts(query: str) -> list[dict[str, Any]]:
    """Find podcast feeds by name with Apple's public search API."""
    async with httpx.AsyncClient(headers={"User-Agent": USER_AGENT}, timeout=15) as client:
        response = await client.get("https://itunes.apple.com/search",
                                    params={"media": "podcast", "term": query, "limit": 24})
        response.raise_for_status()
        results = response.json().get("results", [])
    return [{"title": r.get("collectionName"), "author": r.get("artistName"), "feed_url": r.get("feedUrl"),
             "image": r.get("artworkUrl600") or r.get("artworkUrl100"), "episodes": r.get("trackCount"),
             "genre": r.get("primaryGenreName")} for r in results if r.get("feedUrl")]


def episodes_from(feed: Feed) -> list[dict[str, Any]]:
    out = []
    for e in sorted(feed.entries, key=lambda e: -e.timestamp):
        if not e.enclosure_url:
            continue
        date = time.strftime("%Y-%m-%d", time.gmtime(e.timestamp)) if e.timestamp else ""
        ext = filename_for(e.enclosure_url, mime=e.enclosure_type).rsplit(".", 1)[-1][:5]
        out.append({"id": file_id(e.guid or e.enclosure_url), "url": e.enclosure_url, "name": e.title,
                    "save_as": safe_filename(f"{date} {e.title}.{ext}".strip()), "category": classify(e.enclosure_url, "audio", e.enclosure_type) or "audio",
                    "bytes": e.enclosure_length, "saved": False, "path": None, "published": e.published,
                    "timestamp": e.timestamp, "duration": e.duration, "subdir": "episodes"})
    return out


async def refresh_podcast(ctx: JobContext, library: Library, feed_url: str, item: Item | None) -> tuple[Item, int]:
    client = await ctx.http()
    response = await client.get(feed_url)
    response.raise_for_status()
    feed = parse_feed(response.text)
    episodes = episodes_from(feed)
    if item is None:
        item = library.new_item("podcast", feed.title, feed_url, author=feed.author, description=feed.description,
                                site=urlparse(feed.link or feed_url).hostname or "")
        item.data.update(files=[], pace_key="api")
        if feed.image:
            try:
                img = await client.get(feed.image)
                ext = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}.get(img.headers.get("content-type", "").split(";")[0])
                if img.status_code == 200 and ext:
                    (library.item_dir(item.id) / f"cover.{ext}").write_bytes(img.content)
                    item.cover_file = f"cover.{ext}"
            except httpx.HTTPError:
                pass
    known = {f["id"] for f in item.data.get("files", [])}
    new = [e for e in episodes if e["id"] not in known]
    item.data["files"] = sorted(item.data.get("files", []) + new, key=lambda f: -(f.get("timestamp") or 0))
    item.data["checked_at"] = time.time()
    library.save(item)
    return item, len(new)


async def run_podcast(ctx: JobContext) -> None:
    params = ctx.job.params
    library = ctx.library
    item = library.get(params["item_id"]) if params.get("item_id") else library.find_by_source("podcast", params.get("url", ""))
    item, new = await refresh_podcast(ctx, library, item.source_url if item else params["url"], item)
    if "follow_updates" in params:
        item.data["follow_updates"] = bool(params["follow_updates"])
        library.save(item)
    ctx.job.item_id, ctx.job.title = item.id, item.title
    ctx.ui.log(f"✓ {item.title}: {len(item.data['files'])} episodes ({new} new)")
    latest = params.get("latest")
    if params.get("file_ids"):
        chosen = params["file_ids"]
    elif latest:
        chosen = [f["id"] for f in item.data["files"][: int(latest)]]
    else:
        chosen = []
    if not chosen:
        ctx.job.result = f"{len(item.data['files'])} episodes listed — open the podcast to choose which to download"
        return
    ctx.job.params.update(item_id=item.id, file_ids=chosen)
    await run_download_files(ctx)
