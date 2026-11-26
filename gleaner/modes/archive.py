"""Page archive: save a page exactly as it looks — screenshot, single-file MHTML, PDF and readable text."""

from __future__ import annotations

import base64
import contextlib
import time
from urllib.parse import urlparse

from playwright.async_api import Error as PlaywrightError

from ..core import clean_title
from ..jobs import JobContext
from ..library import safe_filename
from ..pagekit import PageSession
from .book import with_retries


async def run_archive(ctx: JobContext) -> None:
    params = ctx.job.params
    library = ctx.library
    url = params["url"]
    session = await ctx.browser.ensure()
    ps = PageSession(session, ctx.ui)
    ctx.ui.set_units(["open", "screenshot", "mhtml", "pdf", "text"])
    ctx.ui.unit("open", "active")
    await with_retries(ctx, "page", lambda: ps.goto(url), session=ps.session)
    await ps.scroll_through(25)
    await ps.settle(3000)
    title = clean_title(await ps.title()) or urlparse(url).hostname or "Page"
    ctx.ui.unit("open", "ok")
    item = library.new_item("archive", title, url, site=urlparse(url).hostname or "")
    item.data.update(captured_at=time.time(), files=[])
    ctx.job.item_id, ctx.job.title = item.id, title
    stamp = time.strftime("%Y-%m-%d %H%M")
    base = safe_filename(f"{title[:60]} ({stamp})")
    page = ps.page
    files = item.data["files"]

    def record(path, kind: str) -> None:  # type: ignore[no-untyped-def]
        files.append({"id": kind, "url": url, "name": path.name, "category": kind, "saved": True,
                      "bytes": path.stat().st_size, "path": path.relative_to(library.item_dir(item.id)).as_posix()})

    if "screenshot" in params.get("parts", ["screenshot", "mhtml", "pdf", "text"]):
        ctx.ui.unit("screenshot", "active")
        try:
            path = library.unique_file_path(item.id, f"{base}.png")
            await page.screenshot(path=str(path), full_page=True, timeout=120_000)
            record(path, "screenshot")
            ctx.ui.unit("screenshot", "ok")
        except PlaywrightError as exc:
            ctx.ui.unit("screenshot", "fail")
            ctx.ui.log(f"✗ Screenshot: {str(exc).splitlines()[0]}", "error")
    else:
        ctx.ui.unit("screenshot", "skip")

    cdp = None
    with contextlib.suppress(PlaywrightError):
        cdp = await page.context.new_cdp_session(page)

    ctx.ui.unit("mhtml", "active")
    try:
        if cdp is None:
            raise PlaywrightError("no DevTools session")
        snapshot = await cdp.send("Page.captureSnapshot", {"format": "mhtml"})
        path = library.unique_file_path(item.id, f"{base}.mhtml")
        path.write_text(snapshot["data"], encoding="utf-8", newline="")
        record(path, "mhtml")
        ctx.ui.unit("mhtml", "ok")
        ctx.ui.log("✓ Single-file copy saved (.mhtml — opens in Chrome or Edge with images and styles)")
    except PlaywrightError as exc:
        ctx.ui.unit("mhtml", "fail")
        ctx.ui.log(f"✗ Single-file copy: {str(exc).splitlines()[0]}", "error")

    ctx.ui.unit("pdf", "active")
    try:
        if cdp is None:
            raise PlaywrightError("no DevTools session")
        pdf = await cdp.send("Page.printToPDF", {"printBackground": True, "preferCSSPageSize": True})
        path = library.unique_file_path(item.id, f"{base}.pdf")
        path.write_bytes(base64.b64decode(pdf["data"]))
        record(path, "pdf")
        ctx.ui.unit("pdf", "ok")
    except PlaywrightError as exc:
        ctx.ui.unit("pdf", "fail")
        ctx.ui.log(f"✗ PDF isn't available in this browser mode ({str(exc).splitlines()[0][:80]}). "
                   "Use the screenshot or .mhtml copy instead.", "warn")

    ctx.ui.unit("text", "active")
    readable = await ps.readable()
    if readable:
        path = library.unique_file_path(item.id, f"{base}.md")
        path.write_text(f"# {readable.title or title}\n\nSource: {url}\nSaved: {stamp}\n\n" + "\n\n".join(readable.paragraphs) + "\n",
                        encoding="utf-8")
        record(path, "text")
        ctx.ui.unit("text", "ok")
    else:
        ctx.ui.unit("text", "skip")
    if cdp is not None:
        with contextlib.suppress(PlaywrightError):
            await cdp.detach()
    library.save(item)
    ctx.job.result = f"Archived {len(files)} copies of the page"
