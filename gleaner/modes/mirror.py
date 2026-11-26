"""Site mirror: save a small site (docs, a blog) for offline use. Follows robots.txt and paces itself."""

from __future__ import annotations

import asyncio
import contextlib
import html
import re
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

from playwright.async_api import Error as PlaywrightError

from ..core import FetchError
from ..exports import export_item
from ..filekit import url_ext
from ..jobs import USER_AGENT, JobContext
from ..library import safe_filename
from ..pagekit import PageSession, normalize_link, same_site
from .book import with_retries

PAGE_EXTS = {"", "html", "htm", "php", "asp", "aspx", "jsp", "shtml", "xhtml"}
SKIP_PATH_RE = re.compile(r"/(login|logout|signin|signup|register|cart|checkout|account|search|wp-admin|feed)(/|$)", re.I)


async def load_robots(ctx: JobContext, start_url: str) -> RobotFileParser:
    parsed = urlparse(start_url)
    robots = RobotFileParser()
    try:
        client = await ctx.http()
        response = await client.get(f"{parsed.scheme}://{parsed.netloc}/robots.txt")
        robots.parse(response.text.splitlines() if response.status_code == 200 else [])
    except Exception:  # noqa: BLE001 - unreachable robots.txt = no rules
        robots.parse([])
    return robots


async def run_mirror(ctx: JobContext) -> None:
    params = ctx.job.params
    library = ctx.library
    start = normalize_link(params["url"])
    max_pages = max(1, min(int(params.get("max_pages", 30)), 1000))
    max_depth = max(0, min(int(params.get("depth", 3)), 10))
    prefix = urlparse(start).path.rsplit("/", 1)[0] + "/" if params.get("stay_in_folder", True) else "/"
    robots = await load_robots(ctx, start)
    if not robots.can_fetch(USER_AGENT, start):
        raise FetchError("This site's robots.txt asks tools like Gleaner not to save this section.")
    delay = robots.crawl_delay(USER_AGENT)
    if delay:
        ctx.settings.setdefault("delays", {})["mirror"] = max(float(ctx.settings["delays"].get("mirror", 5)), float(delay))
        ctx.ui.log(f"The site asks for {delay}s between pages — Gleaner will respect that.")

    session = await ctx.browser.ensure()
    ps = PageSession(session, ctx.ui)
    item = library.new_item("mirror", urlparse(start).hostname or "Website", start, site=urlparse(start).hostname or "")
    item.data.update(files=[], pages=[], max_pages=max_pages)
    library.save(item)
    ctx.job.item_id, ctx.job.title = item.id, f"Mirror of {item.site}"

    queue: list[tuple[str, int]] = [(start, 0)]
    seen = {start}
    labels: list[str] = []
    number = 0
    while queue and number < max_pages:
        url, depth = queue.pop(0)
        number += 1
        label = str(number)
        labels.append(label)
        ctx.ui.set_units(labels, dict(ctx.job.unit_state))
        await ctx.pace("mirror", f"Next page ({number}/{max_pages})")
        ctx.ui.unit(label, "active")
        try:
            await with_retries(ctx, f"page {number}", lambda u=url: ps.goto(u), session=ps.session)
        except FetchError as exc:
            ctx.ui.unit(label, "fail")
            ctx.ui.log(f"✗ {url}: {exc}", "error")
            continue
        title = (await ps.title()) or url
        readable = await ps.readable()
        if readable:
            library.write_chapter(item.id, number, {"title": readable.title or title, "url": url,
                                                    "paragraphs": readable.paragraphs, "html": readable.html})
        page_file = None
        with contextlib.suppress(PlaywrightError):
            cdp = await ps.page.context.new_cdp_session(ps.page)
            snap = await cdp.send("Page.captureSnapshot", {"format": "mhtml"})
            await cdp.detach()
            path = library.unique_file_path(item.id, safe_filename(f"{number:04d} {title[:60]}.mhtml"), "pages")
            path.write_text(snap["data"], encoding="utf-8", newline="")
            page_file = path.relative_to(library.item_dir(item.id)).as_posix()
            item.data["files"].append({"id": f"p{number}", "url": url, "name": path.name, "category": "page",
                                       "saved": True, "bytes": path.stat().st_size, "path": page_file})
        item.data["pages"].append({"n": number, "url": url, "title": title, "file": page_file})
        ctx.ui.unit(label, "ok")
        ctx.ui.log(f"✓ {title}")
        if depth < max_depth:
            for link in await ps.links():
                href = normalize_link(link["href"])
                parsed = urlparse(href)
                if (href in seen or not same_site(href, start) or not parsed.path.startswith(prefix)
                        or url_ext(href) not in PAGE_EXTS or SKIP_PATH_RE.search(parsed.path)
                        or not robots.can_fetch(USER_AGENT, href)):
                    continue
                seen.add(href)
                queue.append((href, depth + 1))
        library.save(item)

    rows = "\n".join(
        f'<li><a href="{html.escape(p["file"] or p["url"], quote=True)}">{html.escape(p["title"])}</a> '
        f'<small>{html.escape(p["url"])}</small></li>' for p in item.data["pages"])
    index = library.item_dir(item.id) / "files" / "index.html"
    index.parent.mkdir(parents=True, exist_ok=True)
    index.write_text(f"<!DOCTYPE html><meta charset=utf-8><title>{html.escape(item.title)} — offline copy</title>"
                     f"<style>body{{font:16px/1.6 system-ui;max-width:52em;margin:2em auto;padding:0 1em}}small{{color:#667}}</style>"
                     f"<h1>{html.escape(item.title)}</h1><p>Saved {len(item.data['pages'])} pages from {html.escape(start)}. "
                     f"Open a page to view it offline (.mhtml files open in Chrome or Edge).</p><ol>{rows}</ol>",
                     encoding="utf-8")
    item.data["words"] = sum(len(" ".join(c.get("paragraphs", [])).split()) for c in library.iter_chapters(item.id))
    item.data["total"] = number
    library.save(item)
    if library.chapter_numbers(item.id):
        path = await asyncio.to_thread(export_item, library, item.id, "epub")
        ctx.ui.log(f"✓ Built {path.name} (every page as one e-book)")
    ctx.job.result = f"Saved {ctx.job.done} pages"
