"""Files: scan a page for openly offered files and download the ones you pick. Shared by podcasts & media."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx
from playwright.async_api import Error as PlaywrightError

from ..core import FetchError
from ..filekit import (DownloadTooLarge, browser_cookies, classify, file_id, filename_for, human_bytes, stream_download,
                       url_ext)
from ..jobs import USER_AGENT, JobContext
from ..library import Item, Library
from ..pagekit import PageSession

SCAN_JS = """() => {
  const out = [];
  const add = (url, hint, text) => {
    if (!url) return;
    try { url = new URL(url, location.href).href; } catch (e) { return; }
    if (!/^https?:/.test(url)) return;
    out.push({url, hint, text: (text || '').trim().slice(0, 140)});
  };
  const biggest = (srcset) => {
    let best = null, bw = 0;
    for (const part of (srcset || '').split(',')) {
      const [u, w] = part.trim().split(/\\s+/);
      const n = parseFloat(w) || 1;
      if (u && n >= bw) { best = u; bw = n; }
    }
    return best;
  };
  for (const a of document.querySelectorAll('a[href]')) add(a.getAttribute('href'), '', a.innerText || a.getAttribute('download') || a.title);
  for (const img of document.querySelectorAll('img')) {
    add(biggest(img.getAttribute('srcset')) || img.currentSrc || img.getAttribute('src') || img.dataset.src || img.dataset.original, 'image', img.alt);
  }
  for (const s of document.querySelectorAll('picture source[srcset]')) add(biggest(s.getAttribute('srcset')), 'image', '');
  for (const m of document.querySelectorAll('video, audio')) {
    const kind = m.tagName.toLowerCase();
    add(m.currentSrc && !m.currentSrc.startsWith('blob:') ? m.currentSrc : m.getAttribute('src'), kind, m.title);
    for (const s of m.querySelectorAll('source[src]')) add(s.getAttribute('src'), kind, '');
    if (m.poster) add(m.poster, 'image', 'poster');
  }
  for (const t of document.querySelectorAll('track[src]')) add(t.getAttribute('src'), 'document', t.label);
  for (const meta of document.querySelectorAll('meta[property="og:image"], meta[property="og:video"], meta[property="og:audio"], meta[property="og:video:url"], meta[property="og:audio:url"]')) {
    const p = meta.getAttribute('property');
    add(meta.getAttribute('content'), p.includes('video') ? 'video' : p.includes('audio') ? 'audio' : 'image', 'preview');
  }
  return {title: document.title, files: out};
}"""


def manifest_entry(url: str, category: str, name: str = "", **extra: Any) -> dict[str, Any]:
    return {"id": file_id(url), "url": url, "name": name or filename_for(url), "category": category,
            "ext": url_ext(url), "bytes": 0, "saved": False, "path": None, **extra}


async def scan_page(ps: PageSession, url: str) -> tuple[str, list[dict[str, Any]]]:
    await ps.goto(url)
    await ps.scroll_through(15)
    try:
        found = await ps.page.evaluate(SCAN_JS)
    except PlaywrightError as exc:
        raise FetchError(f"couldn't read the page: {exc}") from exc
    entries: dict[str, dict[str, Any]] = {}
    for f in found["files"]:
        category = classify(f["url"], f["hint"])
        if category is None or f["url"] in entries:
            continue
        # plain links to web pages are not files
        if not f["hint"] and not url_ext(f["url"]):
            continue
        entries[f["url"]] = manifest_entry(f["url"], category, label=f["text"])
    return found.get("title") or url, list(entries.values())


async def probe_sizes(ctx: JobContext, files: list[dict[str, Any]], cookies: httpx.Cookies, limit: int = 120) -> None:
    """HEAD requests (4 at a time) to show sizes before downloading. Failures are ignored."""
    import asyncio

    sem = asyncio.Semaphore(4)

    async def one(entry: dict[str, Any], client: httpx.AsyncClient) -> None:
        async with sem:
            try:
                response = await client.head(entry["url"])
                if response.status_code < 400:
                    entry["bytes"] = int(response.headers.get("content-length") or 0)
                    entry["mime"] = response.headers.get("content-type", "").split(";")[0]
            except Exception:  # noqa: BLE001
                pass

    async with httpx.AsyncClient(headers={"User-Agent": USER_AGENT}, cookies=cookies, follow_redirects=True, timeout=10) as client:
        await asyncio.gather(*(one(f, client) for f in files[:limit]))


async def run_scan(ctx: JobContext) -> None:
    """Scan a page and store what was found as a 'files' item (nothing is downloaded yet)."""
    params = ctx.job.params
    session = await ctx.browser.ensure()
    ps = PageSession(session, ctx.ui)
    ctx.ui.set_status("Looking for files on the page…")
    title, files = await scan_page(ps, params["url"])
    cookies = await browser_cookies(session.context, params["url"])
    await probe_sizes(ctx, files, cookies)
    item = ctx.library.new_item("files", title, params["url"], site=urlparse(params["url"]).hostname or "")
    item.data.update(files=files, use_browser_cookies=True, page_url=params["url"])
    ctx.library.save(item)
    ctx.job.item_id, ctx.job.title = item.id, f"Files on {item.site}"
    counts: dict[str, int] = {}
    for f in files:
        counts[f["category"]] = counts.get(f["category"], 0) + 1
    summary = ", ".join(f"{n} {c}{'s' if n != 1 else ''}" for c, n in sorted(counts.items(), key=lambda kv: -kv[1]))
    ctx.ui.log(f"✓ Found {len(files)} files: {summary or 'none'}")
    ctx.job.result = f"Found {len(files)} files — open the item to choose which to save"
    if params.get("download_all") and files:
        params2 = {"item_id": item.id, "file_ids": [f["id"] for f in files]}
        ctx.job.params.update(params2)
        await run_download_files(ctx)


async def run_download_files(ctx: JobContext) -> None:
    params = ctx.job.params
    library: Library = ctx.library
    item: Item = library.get(params["item_id"])
    wanted = set(params.get("file_ids") or [f["id"] for f in item.data.get("files", [])])
    files = [f for f in item.data.get("files", []) if f["id"] in wanted]
    ctx.job.item_id, ctx.job.title = item.id, item.title
    ctx.ui.set_units([f["id"] for f in files], {f["id"]: "skip" for f in files if f.get("saved")})
    ctx.job.done = sum(1 for f in files if f.get("saved"))
    context = None
    if item.data.get("use_browser_cookies"):
        context = (await ctx.browser.ensure()).context
    max_bytes = int(ctx.settings.get("max_file_mb", 4096)) * 1024 * 1024
    pace_key = item.data.get("pace_key", "files")
    for entry in files:
        if entry.get("saved"):
            continue
        await ctx.pace(pace_key, f"Next file: {entry['name'][:40]}")
        ctx.ui.unit(entry["id"], "active")
        subdir = entry.get("subdir") or entry.get("category", "")

        def dest(name: str, entry: dict[str, Any] = entry, subdir: str = subdir) -> Any:
            return library.unique_file_path(item.id, entry.get("save_as") or name, subdir)

        def progress(name: str, done: int, total: int | None) -> None:
            ctx.ui.set_status(f"{name[:50]}: {human_bytes(done)}" + (f" of {human_bytes(total)}" if total else ""))

        try:
            cookies = await browser_cookies(context, entry["url"]) if context else None
            path, size, mime = await stream_download(entry["url"], dest, user_agent=USER_AGENT, cookies=cookies,
                                                     referer=item.data.get("page_url"), max_bytes=max_bytes,
                                                     progress=progress, context=context)
        except (httpx.HTTPError, DownloadTooLarge, PlaywrightError, OSError) as exc:
            ctx.ui.unit(entry["id"], "fail")
            ctx.ui.log(f"✗ {entry['name']}: {str(exc).splitlines()[0][:160]}", "error")
            continue
        entry.update(saved=True, bytes=size, mime=mime, path=path.relative_to(library.item_dir(item.id)).as_posix(),
                     name=path.name)
        item.data["files"] = [entry if f["id"] == entry["id"] else f for f in item.data["files"]]
        library.save(item)
        ctx.ui.unit(entry["id"], "ok")
        ctx.ui.log(f"✓ {path.name} ({human_bytes(size)})")
        if entry.get("attribution"):
            sidecar = path.with_name(path.name + ".license.txt")
            sidecar.write_text(entry["attribution"], encoding="utf-8")
    ctx.job.result = f"{ctx.job.done} file(s) saved" + (f", {ctx.job.failed} failed" if ctx.job.failed else "")
