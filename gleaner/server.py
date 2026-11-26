"""Local web server: JSON API, live events (SSE) and the single-page app. Binds to 127.0.0.1 only."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import platform
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import __version__
from .browser import BrowserManager
from .core import FetchError, SessionError, clean_title
from .exports import FORMATS, apply_replacements, export_item
from .feeds import looks_like_feed, parse_feed
from .filekit import classify, human_bytes
from .jobs import USER_AGENT, JobManager
from .library import FILE_KINDS, TEXT_KINDS, Library
from .registry import submit

WEB_DIR = Path(__file__).parent / "web"
STREAMING_HOSTS = re.compile(
    r"(^|\.)(youtube\.com|youtu\.be|netflix\.com|spotify\.com|music\.apple\.com|tv\.apple\.com|podcasts\.apple\.com|"
    r"primevideo\.com|disneyplus\.com|hulu\.com|max\.com|hbomax\.com|twitch\.tv|soundcloud\.com|tidal\.com|deezer\.com|"
    r"vimeo\.com|dailymotion\.com|tiktok\.com|instagram\.com|facebook\.com|x\.com|twitter\.com|crunchyroll\.com|"
    r"peacocktv\.com|paramountplus\.com|audible\.com|kindle\.amazon\.com|read\.amazon\.com|scribd\.com)$", re.I)
BOOKISH = re.compile(r"novel|chapter|/book|/serie|serial|episode|fiction|manga|/read/|webnovel|/story|/stories|/works/", re.I)


class PreviewUI:
    """UI adapter for quick look-ups that run outside the job queue (they report via global notices)."""

    def __init__(self, manager: JobManager) -> None:
        self.manager = manager

    def log(self, message: Any, level: str = "info") -> None:
        pass

    def bell(self) -> None:
        pass

    def set_status(self, description: str, info: str = "") -> None:
        pass

    async def countdown(self, seconds: float, label: str) -> None:
        await asyncio.sleep(seconds)

    def challenge_started(self, reason: str) -> None:
        self.manager.broadcast({"type": "challenge", "reason": reason})

    def challenge_cleared(self) -> None:
        self.manager.broadcast({"type": "challenge_cleared"})


class LocalOnly(BaseHTTPMiddleware):
    """Blocks DNS-rebinding and cross-site requests: only our own page may call the API."""

    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        host = (request.headers.get("host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost", "[::1]"):
            return JSONResponse({"error": "Gleaner only accepts requests from this computer."}, status_code=403)
        if request.method not in ("GET", "HEAD") and request.headers.get("x-gleaner") != "1":
            return JSONResponse({"error": "Missing X-Gleaner header."}, status_code=403)
        origin = request.headers.get("origin")
        if origin and (urlparse(origin).hostname or "") not in ("127.0.0.1", "localhost", "::1"):
            return JSONResponse({"error": "Cross-site request refused."}, status_code=403)
        return await call_next(request)


def error(message: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def open_in_os(path: Path) -> None:
    if platform.system() == "Windows":
        os.startfile(str(path))  # type: ignore[attr-defined]
    elif platform.system() == "Darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def create_app(library: Library) -> Starlette:
    browser = BrowserManager(library)
    manager = JobManager(library, browser)
    state: dict[str, Any] = {}

    async def scheduler() -> None:
        """Runs the daily update check at the time chosen in Settings (while Gleaner is open)."""
        while True:
            await asyncio.sleep(30)
            settings = library.settings()
            if not settings.get("autoupdate_enabled"):
                continue
            now = datetime.now()
            today = now.strftime("%Y-%m-%d")
            if now.strftime("%H:%M") >= settings.get("autoupdate_time", "07:30") and state.get("last_auto") != today:
                marker = library.root / ".last_auto"
                if marker.exists() and marker.read_text().strip() == today:
                    state["last_auto"] = today
                    continue
                marker.write_text(today)
                state["last_auto"] = today
                submit(manager, "check", {"download": True}, title="Daily update")

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette):  # type: ignore[no-untyped-def]
        manager.start()
        task = asyncio.create_task(scheduler())
        yield
        task.cancel()
        await manager.stop()
        await browser.shutdown()

    # ------------------------------------------------------------------ helpers
    async def body(request: Request) -> dict[str, Any]:
        try:
            data = await request.json()
            return data if isinstance(data, dict) else {}
        except (ValueError, json.JSONDecodeError):
            return {}

    def item_or_404(item_id: str):  # type: ignore[no-untyped-def]
        try:
            return library.get(item_id)
        except KeyError:
            return None

    # ------------------------------------------------------------------ app & state
    async def index(request: Request) -> Response:
        return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-store"})

    async def api_state(request: Request) -> Response:
        from .tts import backend

        return JSONResponse({"version": __version__, "library": str(library.root), "settings": library.settings(),
                             "browser": browser.status(), "tts": backend(), "platform": platform.system()})

    async def api_settings(request: Request) -> Response:
        return JSONResponse(library.save_settings(await body(request)))

    async def api_browser_start(request: Request) -> Response:
        try:
            await browser.ensure()
        except SessionError as exc:
            return error(str(exc), 503)
        return JSONResponse(browser.status())

    async def api_open_library(request: Request) -> Response:
        open_in_os(library.root)
        return JSONResponse({"ok": True})

    # ------------------------------------------------------------------ detection & previews
    async def api_detect(request: Request) -> Response:
        url = (await body(request)).get("url", "").strip()
        if not url:
            return error("Paste a link first.")
        if not re.match(r"^https?://", url, re.I):
            url = "https://" + url
        parsed = urlparse(url)
        host = parsed.hostname or ""
        if not host or "." not in host:
            return error("That doesn't look like a web address.")
        if STREAMING_HOSTS.search(host):
            from .discover import embed_for

            card = await embed_for(url)
            return JSONResponse({"url": url, "kind": "streaming", "card": card, "message":
                                 f"{host} streams its videos and music, so Gleaner doesn't download them — "
                                 + ("but you can watch or listen here in its own player, and save it to your list."
                                    if card else "and this kind of link can't be played inside Gleaner. Open it on the site.")})
        from .modes.book import is_wtr
        from .modes.wiki import is_wiki

        if is_wiki(url):
            return JSONResponse({"url": url, "kind": "wiki", "options": ["wiki", "article", "archive"]})
        match = re.match(r"^/details/([^/?#]+)", parsed.path)
        if host.endswith("archive.org") and match:
            return JSONResponse({"url": url, "kind": "ia_item", "identifier": match.group(1), "options": ["ia_item"]})
        if is_wtr(url):
            return JSONResponse({"url": url, "kind": "book", "options": ["book"]})
        category = classify(url)
        if category and category != "data":
            return JSONResponse({"url": url, "kind": "file", "category": category, "options": ["file"]})
        feed = None
        with contextlib.suppress(Exception):
            async with httpx.AsyncClient(headers={"User-Agent": USER_AGENT}, timeout=8, follow_redirects=True) as client:
                response = await client.get(url)
                if response.status_code < 400 and looks_like_feed(response.text):
                    feed = parse_feed(response.text)
        if feed is not None:
            kind = "podcast" if feed.is_podcast else "feed"
            return JSONResponse({"url": url, "kind": kind, "title": feed.title, "entries": len(feed.entries),
                                 "options": ["podcast"] if kind == "podcast" else ["feed"]})
        suggested = "book" if BOOKISH.search(url) else "article"
        return JSONResponse({"url": url, "kind": "page", "suggested": suggested,
                             "options": ["book", "article", "archive", "scan", "mirror"]})

    async def api_preview_book(request: Request) -> Response:
        from .modes.book import PLAN_CACHE, analyze, canonical_book_url, plan_dict
        from .pagekit import temporary_page

        url = (await body(request)).get("url", "").strip()
        try:
            async with temporary_page(browser, PreviewUI(manager)) as ps:
                plan = await analyze(ps, url)
        except SessionError as exc:
            return error(str(exc), 503)
        except FetchError as exc:
            return error(f"Couldn't read that page: {exc}", 502)
        PLAN_CACHE[canonical_book_url(url)] = (time.time(), plan)
        data = plan_dict(plan)
        existing = library.find_by_source("book", plan.source_url)
        data["existing"] = library.summary(existing) if existing else None
        return JSONResponse(data)

    async def api_preview_file(request: Request) -> Response:
        """A direct file link: create a one-file item and download it."""
        from .filekit import file_id, filename_for

        url = (await body(request)).get("url", "").strip()
        item = library.find_by_source("files", url) or library.new_item("files", filename_for(url), url,
                                                                       site=urlparse(url).hostname or "")
        item.data.setdefault("files", [{"id": file_id(url), "url": url, "name": filename_for(url),
                                        "category": classify(url) or "file", "bytes": 0, "saved": False, "path": None}])
        item.data["use_browser_cookies"] = True
        library.save(item)
        job = submit(manager, "download_files", {"item_id": item.id}, title=item.title)
        return JSONResponse({"job": job.snapshot(), "item_id": item.id})

    # ------------------------------------------------------------------ jobs
    async def api_jobs(request: Request) -> Response:
        if request.method == "GET":
            return JSONResponse({"jobs": manager.list()})
        data = await body(request)
        kind = data.get("kind", "")
        params = data.get("params") or {}
        if params.get("item_id") and manager.busy_item(params["item_id"]) and kind not in ("audiobook",):
            return error("That item is already being worked on. Wait for it to finish, or stop it in Activity.", 409)
        try:
            job = submit(manager, kind, params, title=data.get("title"))
        except ValueError as exc:
            return error(str(exc))
        return JSONResponse({"job": job.snapshot()})

    async def api_job(request: Request) -> Response:
        job = manager.jobs.get(request.path_params["job_id"])
        if job is None:
            return error("No such job.", 404)
        return JSONResponse({"job": job.snapshot()})

    async def api_job_cancel(request: Request) -> Response:
        return JSONResponse({"ok": manager.cancel(request.path_params["job_id"])})

    async def api_events(request: Request) -> Response:
        queue = manager.subscribe()

        async def stream():  # type: ignore[no-untyped-def]
            try:
                yield f"data: {json.dumps({'type': 'hello', 'jobs': manager.list()})}\n\n"
                while True:
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=15)
                        yield f"data: {json.dumps(event, default=str)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keep-alive\n\n"
                    if await request.is_disconnected():
                        break
            finally:
                manager.unsubscribe(queue)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    # ------------------------------------------------------------------ library
    async def api_items(request: Request) -> Response:
        items = [library.summary(i) for i in library.items()]
        stats = {"items": len(items),
                 "chapters": sum(i.get("downloaded", 0) for i in items if i["kind"] in TEXT_KINDS),
                 "words": sum(i.get("words", 0) or 0 for i in items),
                 "bytes": sum(i.get("bytes", 0) or 0 for i in items),
                 "new": sum(1 for i in items if i.get("new_available"))}
        return JSONResponse({"items": items, "stats": stats})

    async def api_item(request: Request) -> Response:
        item = item_or_404(request.path_params["item_id"])
        if item is None:
            return error("That item no longer exists.", 404)
        if request.method == "DELETE":
            if manager.busy_item(item.id):
                return error("Stop the running job for this item first.", 409)
            library.delete(item.id)
            manager.broadcast({"type": "library"})
            return JSONResponse({"ok": True})
        if request.method == "PATCH":
            patch = await body(request)
            if "title" in patch and patch["title"].strip():
                item.title = patch["title"].strip()[:300]
                item.data["custom_title"] = True
            if "follow_updates" in patch:
                item.data["follow_updates"] = bool(patch["follow_updates"])
            if "replacements" in patch and isinstance(patch["replacements"], list):
                item.data["replacements"] = [{"find": str(r.get("find", ""))[:200], "replace": str(r.get("replace", ""))[:200]}
                                             for r in patch["replacements"] if r.get("find")]
            if "author" in patch:
                item.author = str(patch["author"])[:200]
            library.save(item)
            manager.broadcast({"type": "library"})
        info = library.summary(item)
        downloaded = set(library.chapter_numbers(item.id))
        if item.kind in TEXT_KINDS:
            refs = {r["n"]: r for r in item.data.get("refs", [])}
            chapters = []
            for n in sorted(set(refs) | downloaded):
                title = refs.get(n, {}).get("title")
                if not title and n in downloaded:
                    title = (library.read_chapter(item.id, n) or {}).get("title")
                chapters.append({"n": n, "title": title or f"Chapter {n}", "saved": n in downloaded})
            info["chapters"] = chapters
            info["mode"] = item.data.get("mode")
            info["notes"] = item.data.get("notes")
        if item.kind in FILE_KINDS or item.kind == "mirror":
            info["files"] = item.data.get("files", [])
        if item.kind == "links":
            info["links"] = item.data.get("links", [])
        info["replacements"] = item.data.get("replacements", [])
        info["audio"] = item.data.get("audio", [])
        exports = library.item_dir(item.id) / "exports"
        info["exports"] = sorted(p.name for p in exports.glob("*") if p.is_file() and not p.name.endswith(".tmp")) if exports.exists() else []
        info["description"] = item.description
        info["busy"] = manager.busy_item(item.id)
        return JSONResponse(info)

    async def api_chapter(request: Request) -> Response:
        item = item_or_404(request.path_params["item_id"])
        n = int(request.path_params["n"])
        chapter = library.read_chapter(item.id, n) if item else None
        if chapter is None:
            return error("That chapter hasn't been downloaded yet.", 404)
        numbers = library.chapter_numbers(item.id)
        index = numbers.index(n)
        chapter = apply_replacements(item, chapter)
        chapter["prev"] = numbers[index - 1] if index > 0 else None
        chapter["next"] = numbers[index + 1] if index + 1 < len(numbers) else None
        chapter["item_title"] = item.title
        chapter["kind"] = item.kind
        return JSONResponse(chapter)

    async def api_cover(request: Request) -> Response:
        item = item_or_404(request.path_params["item_id"])
        if not item or not item.cover_file:
            return Response(status_code=404)
        return FileResponse(library.item_dir(item.id) / item.cover_file, headers={"Cache-Control": "max-age=3600"})

    async def api_raw(request: Request) -> Response:
        item = item_or_404(request.path_params["item_id"])
        if item is None:
            return Response(status_code=404)
        try:
            path = library.resolve_inside(item.id, request.path_params["path"])
        except PermissionError:
            return Response(status_code=403)
        if not path.is_file():
            return Response(status_code=404)
        if request.query_params.get("download"):
            return FileResponse(path, filename=path.name)
        return FileResponse(path)

    async def api_export(request: Request) -> Response:
        item = item_or_404(request.path_params["item_id"])
        fmt = (await body(request)).get("format", "epub")
        if item is None or fmt not in FORMATS:
            return error("Unknown item or format.")
        try:
            path = await asyncio.to_thread(export_item, library, item.id, fmt)
        except ValueError as exc:
            return error(str(exc))
        rel = path.relative_to(library.item_dir(item.id)).as_posix()
        return JSONResponse({"name": path.name, "url": f"/api/items/{item.id}/raw/{rel}?download=1",
                             "size": human_bytes(path.stat().st_size)})

    async def api_open(request: Request) -> Response:
        item = item_or_404(request.path_params["item_id"])
        if item is None:
            return error("That item no longer exists.", 404)
        open_in_os(library.item_dir(item.id))
        return JSONResponse({"ok": True})

    # ------------------------------------------------------------------ search
    async def api_search(request: Request) -> Response:
        q = (request.query_params.get("q") or "").strip()
        if len(q) < 2:
            return JSONResponse({"results": []})
        pattern = re.compile(re.escape(q), re.I)
        results: list[dict[str, Any]] = []

        def scan() -> None:
            for item in library.items():
                if item.kind not in TEXT_KINDS:
                    continue
                for chapter in library.iter_chapters(item.id):
                    text = chapter.get("raw_text") or "\n".join(chapter.get("paragraphs", []))
                    match = pattern.search(text)
                    if match:
                        a, b = max(0, match.start() - 70), min(len(text), match.end() + 90)
                        results.append({"item_id": item.id, "item_title": item.title, "n": chapter["chapter_number"],
                                        "title": chapter.get("title"), "snippet": ("…" if a else "") + text[a:b].replace("\n", " ") + "…",
                                        "count": len(pattern.findall(text))})
                        if len(results) >= 60:
                            return

        await asyncio.to_thread(scan)
        return JSONResponse({"results": results})

    async def api_media_search(request: Request) -> Response:
        from .modes.media import commons_search, ia_search

        q = (request.query_params.get("q") or "").strip()
        source = request.query_params.get("source", "ia")
        media = request.query_params.get("type", "any")
        if not q:
            return JSONResponse({"results": []})
        try:
            if source == "commons":
                results = await commons_search(q, media)
            else:
                results = await ia_search(q, media, request.query_params.get("open", "1") == "1")
        except httpx.HTTPError as exc:
            return error(f"The search service didn't answer ({exc.__class__.__name__}). Check your connection.", 502)
        return JSONResponse({"results": results})

    async def api_commons_save(request: Request) -> Response:
        from .modes.media import commons_collection, commons_entry

        result = await body(request)
        if not result.get("url"):
            return error("Missing file.")
        item = commons_collection(library)
        entry = commons_entry(result)
        if entry["id"] not in {f["id"] for f in item.data["files"]}:
            item.data["files"].insert(0, entry)
            library.save(item)
        job = submit(manager, "download_files", {"item_id": item.id, "file_ids": [entry["id"]]}, title=entry["name"])
        return JSONResponse({"job": job.snapshot()})

    async def api_podcast_search(request: Request) -> Response:
        from .modes.podcast import search_podcasts

        q = (request.query_params.get("q") or "").strip()
        if not q:
            return JSONResponse({"results": []})
        try:
            return JSONResponse({"results": await search_podcasts(q)})
        except httpx.HTTPError as exc:
            return error(f"Podcast search didn't answer ({exc.__class__.__name__}).", 502)

    async def api_voices(request: Request) -> Response:
        from .tts import backend, list_voices

        return JSONResponse({"backend": backend(), "voices": await asyncio.to_thread(list_voices)})

    # ------------------------------------------------------------------ discover
    async def api_discover_sources(request: Request) -> Response:
        from .discover import source_list

        return JSONResponse({"sources": source_list(library.settings())})

    async def api_discover_search(request: Request) -> Response:
        from .discover import NeedsKey, search

        q = (request.query_params.get("q") or "").strip()
        source = request.query_params.get("source", "")
        if not q:
            return JSONResponse({"results": []})
        try:
            results = await search(source, q, library.settings())
        except KeyError:
            return error("Unknown source.", 404)
        except NeedsKey as exc:
            return JSONResponse({"results": [], "needs_key": str(exc)})
        except (httpx.HTTPError, ValueError) as exc:
            return error(f"Couldn't reach this source ({exc.__class__.__name__}).", 502)
        return JSONResponse({"results": results})

    async def api_discover_read(request: Request) -> Response:
        from .discover import read_gutenberg, read_wiki
        from .pagekit import temporary_page

        p = request.query_params
        try:
            if p.get("type") == "wiki":
                return JSONResponse(await read_wiki(p.get("lang", "en"), p.get("title", "")))
            if p.get("type") == "gutenberg":
                return JSONResponse(await read_gutenberg(int(p.get("id", "0"))))
            if p.get("type") == "web":
                url = p.get("url", "")
                async with temporary_page(browser, PreviewUI(manager)) as ps:
                    await ps.goto(url)
                    readable = await ps.readable()
                if readable is None:
                    return error("Couldn't find readable text on that page. Open it on the site instead.", 422)
                return JSONResponse({"title": clean_title(readable.title) or readable.title, "html": readable.html, "source": url,
                                     "credit": readable.site_name or urlparse(url).hostname})
        except SessionError as exc:
            return error(str(exc), 503)
        except (httpx.HTTPError, FetchError, KeyError, ValueError) as exc:
            return error(f"Couldn't load it: {exc}", 502)
        return error("Unknown reading source.")

    async def api_discover_podcast(request: Request) -> Response:
        from .feeds import entry_dict

        feed_url = request.query_params.get("feed", "")
        try:
            async with httpx.AsyncClient(headers={"User-Agent": USER_AGENT}, timeout=20, follow_redirects=True) as client:
                response = await client.get(feed_url)
                response.raise_for_status()
            feed = parse_feed(response.text)
        except (httpx.HTTPError, ValueError) as exc:
            return error(f"Couldn't load the podcast feed: {exc}", 502)
        episodes = [entry_dict(e) for e in sorted(feed.entries, key=lambda e: -e.timestamp) if e.enclosure_url][:60]
        return JSONResponse({"title": feed.title, "author": feed.author, "image": feed.image, "description": feed.description[:600],
                             "episodes": episodes})

    async def api_discover_embed(request: Request) -> Response:
        from .discover import embed_for

        card = await embed_for((await body(request)).get("url", ""))
        if card is None:
            return error("Gleaner can't play links from that site inside the app.", 404)
        return JSONResponse(card)

    def save_card(card: dict[str, Any]) -> Any:
        from .filekit import file_id

        item = library.find_by_source("links", "gleaner:watchlist")
        if item is None:
            item = library.new_item("links", "Watch & listen list", "gleaner:watchlist",
                                    description="Videos, music and stations you saved. They play in each site's own player.")
            item.data["links"] = []
        entry = {k: card.get(k) for k in ("source", "kind", "title", "creator", "thumb", "page", "play", "duration", "provider")}
        entry["id"] = file_id(card.get("page") or card.get("play", {}).get("src", ""))
        entry["saved_at"] = time.time()
        if entry["id"] not in {x["id"] for x in item.data.get("links", [])}:
            item.data.setdefault("links", []).insert(0, entry)
        library.save(item)
        manager.broadcast({"type": "library"})
        return item

    def file_collection(name: str):  # type: ignore[no-untyped-def]
        source = f"gleaner:collection:{name}"
        item = library.find_by_source("media", source)
        if item is None:
            item = library.new_item("media", name, source, site=name,
                                    description=f"Files you saved from {name}. A .license.txt next to each says how to credit it.")
            item.data.update(files=[], pace_key="api")
            library.save(item)
        return item

    async def api_discover_save(request: Request) -> Response:
        from .discover import peertube_download
        from .filekit import classify, file_id
        from .modes.media import commons_collection, commons_entry

        card = await body(request)
        save = card.get("save") or {}
        action = save.get("action")
        try:
            if action == "link":
                save_card(card)
                return JSONResponse({"message": "Saved to your Watch & listen list."})
            if action == "ia_item":
                job = submit(manager, "ia_item", {"identifier": save["identifier"]}, title=card.get("title"))
                return JSONResponse({"message": "Listing its files…", "job": job.snapshot(), "open_item_when_done": True})
            if action == "podcast":
                job = submit(manager, "podcast", {"url": save["url"], "latest": 0, "follow_updates": True}, title=card.get("title"))
                return JSONResponse({"message": "Subscribed — new episodes will download automatically.", "job": job.snapshot()})
            if action == "wiki":
                job = submit(manager, "wiki", {"url": save["url"], "depth": 0, "formats": ["epub"]}, title=card.get("title"))
                return JSONResponse({"message": "Saving the article as a book…", "job": job.snapshot()})
            if action == "article":
                job = submit(manager, "articles", {"url": save["url"], "formats": ["epub"]}, title=card.get("title"))
                return JSONResponse({"message": "Saving the article…", "job": job.snapshot()})
            if action == "commons":
                item = commons_collection(library)
                entry = commons_entry(save["result"])
                if entry["id"] not in {f["id"] for f in item.data["files"]}:
                    item.data["files"].insert(0, entry)
                    library.save(item)
                job = submit(manager, "download_files", {"item_id": item.id, "file_ids": [entry["id"]]}, title=entry["name"])
                return JSONResponse({"message": "Downloading…", "job": job.snapshot()})
            if action in ("file", "peertube"):
                if action == "peertube":
                    found = await peertube_download(save["host"], save["uuid"])
                    if found is None:
                        save_card(card)
                        return JSONResponse({"message": "The uploader hasn't allowed downloads, so it's saved to your Watch & listen list instead."})
                    save = {**found, "collection": "PeerTube"}
                if not save.get("url"):
                    return error("This one can't be downloaded.")
                item = file_collection(save.get("collection") or "Downloads")
                entry = {"id": file_id(save["url"]), "url": save["url"], "name": save.get("name") or card.get("title") or "file",
                         "save_as": save.get("name"), "category": classify(save["url"]) or ("video" if action == "peertube" else "file"),
                         "bytes": save.get("bytes", 0), "saved": False, "path": None, "attribution": save.get("attribution")}
                if entry["id"] not in {f["id"] for f in item.data["files"]}:
                    item.data["files"].insert(0, entry)
                    library.save(item)
                job = submit(manager, "download_files", {"item_id": item.id, "file_ids": [entry["id"]]}, title=entry["name"])
                return JSONResponse({"message": "Downloading…", "job": job.snapshot()})
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            return error(f"Couldn't save it: {exc}", 502)
        return error("This result can't be saved.")

    async def api_links_remove(request: Request) -> Response:
        item = item_or_404(request.path_params["item_id"])
        link_id = (await body(request)).get("id")
        if item is None or item.kind != "links":
            return error("Not a list.", 404)
        item.data["links"] = [x for x in item.data.get("links", []) if x["id"] != link_id]
        library.save(item)
        return JSONResponse({"ok": True})

    # ------------------------------------------------------------------ create (creator research)
    async def api_ideas_signals(request: Request) -> Response:
        from .ideas import country_signals

        country = (request.query_params.get("country") or "US").strip()[:2]
        return JSONResponse(await country_signals(country, library.settings()))

    async def api_ideas_topic(request: Request) -> Response:
        from .ideas import topic_evidence

        p = request.query_params
        topic = (p.get("topic") or "").strip()
        if not topic:
            return error("Type a topic first.")
        return JSONResponse(await topic_evidence(topic, (p.get("country") or "US")[:2], p.get("country_name", ""),
                                                 (p.get("lang") or "en")[:12], library.settings()))

    async def api_ideas_brief(request: Request) -> Response:
        from .ideas import make_brief

        req = await body(request)
        if not (req.get("topic") or "").strip():
            return error("Choose a topic first.")
        return JSONResponse(await make_brief(req, library.settings()))

    async def api_ideas_save(request: Request) -> Response:
        from .ideas import brief_html

        b = (await body(request)).get("brief") or {}
        if not b.get("title"):
            return error("Nothing to save.")
        html, paragraphs = brief_html(b)
        item = library.new_item("brief", b["title"][:200], "gleaner:brief", author=b.get("platform", ""),
                                description=f"{b.get('platform')} · {b.get('production')} · for {b.get('audience')}")
        item.data["brief"] = b
        library.save(item)
        library.write_chapter(item.id, 1, {"title": b["title"], "html": html, "paragraphs": paragraphs})
        manager.broadcast({"type": "library"})
        return JSONResponse({"item_id": item.id})

    routes = [
        Route("/", index),
        Route("/api/state", api_state),
        Route("/api/settings", api_settings, methods=["POST"]),
        Route("/api/browser/start", api_browser_start, methods=["POST"]),
        Route("/api/library/open", api_open_library, methods=["POST"]),
        Route("/api/detect", api_detect, methods=["POST"]),
        Route("/api/preview/book", api_preview_book, methods=["POST"]),
        Route("/api/file", api_preview_file, methods=["POST"]),
        Route("/api/jobs", api_jobs, methods=["GET", "POST"]),
        Route("/api/jobs/{job_id}", api_job),
        Route("/api/jobs/{job_id}/cancel", api_job_cancel, methods=["POST"]),
        Route("/api/events", api_events),
        Route("/api/items", api_items),
        Route("/api/items/{item_id}", api_item, methods=["GET", "PATCH", "DELETE"]),
        Route("/api/items/{item_id}/chapters/{n:int}", api_chapter),
        Route("/api/items/{item_id}/cover", api_cover),
        Route("/api/items/{item_id}/raw/{path:path}", api_raw),
        Route("/api/items/{item_id}/export", api_export, methods=["POST"]),
        Route("/api/items/{item_id}/open", api_open, methods=["POST"]),
        Route("/api/search", api_search),
        Route("/api/media/search", api_media_search),
        Route("/api/media/commons", api_commons_save, methods=["POST"]),
        Route("/api/podcasts/search", api_podcast_search),
        Route("/api/tts/voices", api_voices),
        Route("/api/discover/sources", api_discover_sources),
        Route("/api/ideas/signals", api_ideas_signals),
        Route("/api/ideas/topic", api_ideas_topic),
        Route("/api/ideas/brief", api_ideas_brief, methods=["POST"]),
        Route("/api/ideas/save", api_ideas_save, methods=["POST"]),
        Route("/api/discover/search", api_discover_search),
        Route("/api/discover/read", api_discover_read),
        Route("/api/discover/podcast", api_discover_podcast),
        Route("/api/discover/embed", api_discover_embed, methods=["POST"]),
        Route("/api/discover/save", api_discover_save, methods=["POST"]),
        Route("/api/items/{item_id}/links/remove", api_links_remove, methods=["POST"]),
        Mount("/static", StaticFiles(directory=WEB_DIR), name="static"),
    ]
    app = Starlette(routes=routes, middleware=[Middleware(LocalOnly)], lifespan=lifespan)
    app.state.manager = manager
    app.state.library = library
    app.state.browser = browser
    return app
