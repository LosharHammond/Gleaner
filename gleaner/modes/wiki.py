"""Wikipedia: an article plus the articles it links to (breadth-first) as an offline e-book, via the official API."""

from __future__ import annotations

import asyncio
import re
from typing import Any
from urllib.parse import quote, unquote, urlparse

from bs4 import BeautifulSoup

from ..exports import export_item
from ..htmlkit import WIKI_JUNK, html_to_paragraphs, sanitize_html
from ..jobs import JobContext
from ..library import Library

WIKI_HOST_RE = re.compile(r"^([a-z\-]{2,12})(?:\.m)?\.wikipedia\.org$", re.I)


def parse_wiki_url(url: str) -> tuple[str, str]:
    """Return ``(lang, title)`` for a Wikipedia article URL."""
    parsed = urlparse(url.strip())
    match = WIKI_HOST_RE.match(parsed.hostname or "")
    if not match:
        raise ValueError("That isn't a Wikipedia article link (…wikipedia.org/wiki/Title).")
    if parsed.path.startswith("/wiki/"):
        title = unquote(parsed.path[len("/wiki/"):])
    else:
        found = re.search(r"(?:^|&)title=([^&]+)", parsed.query)
        if not found:
            raise ValueError("Couldn't find the article title in that link.")
        title = unquote(found.group(1))
    return match.group(1).lower(), title.replace("_", " ")


def is_wiki(url: str) -> bool:
    return bool(WIKI_HOST_RE.match(urlparse(url).hostname or ""))


def article_links(html: str, limit: int) -> list[str]:
    """Titles of other articles linked from the body text, in reading order."""
    soup = BeautifulSoup(html, "lxml")
    for junk in soup.select(WIKI_JUNK + ", .infobox, table, .thumb, figure, .gallery"):
        junk.decompose()
    titles: list[str] = []
    for a in soup.select("p a[href^='/wiki/'], li a[href^='/wiki/']"):
        target = unquote(a["href"][len("/wiki/"):].split("#")[0]).replace("_", " ")
        if not target or ":" in target or target == "Main Page" or target in titles:
            continue
        titles.append(target)
        if len(titles) >= limit:
            break
    return titles


async def fetch_article(ctx: JobContext, lang: str, title: str) -> dict[str, Any]:
    client = await ctx.http()
    api = f"https://{lang}.wikipedia.org/w/api.php"
    response = await client.get(api, params={
        "action": "parse", "page": title, "prop": "text|displaytitle", "format": "json", "formatversion": "2",
        "redirects": "1", "disableeditsection": "1", "disabletoc": "1"})
    response.raise_for_status()
    payload = response.json()
    if "error" in payload:
        raise ValueError(payload["error"].get("info", "Wikipedia returned an error"))
    parsed = payload["parse"]
    raw_html = parsed["text"]
    canonical = parsed["title"]
    html = sanitize_html(raw_html, f"https://{lang}.wikipedia.org/wiki/", wiki=True)
    display = BeautifulSoup(parsed.get("displaytitle") or canonical, "lxml").get_text()
    return {"title": display, "canonical": canonical, "url": f"https://{lang}.wikipedia.org/wiki/{quote(canonical.replace(' ', '_'))}",
            "html": html, "paragraphs": html_to_paragraphs(html), "raw_html": raw_html}


async def fetch_summary(ctx: JobContext, lang: str, title: str) -> dict[str, Any]:
    client = await ctx.http()
    try:
        response = await client.get(f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{quote(title.replace(' ', '_'), safe='')}")
        return response.json() if response.status_code == 200 else {}
    except Exception:  # noqa: BLE001 - the summary is only used for the cover and blurb
        return {}


async def save_wiki_cover(ctx: JobContext, library: Library, item_id: str, image_url: str | None) -> str | None:
    if not image_url:
        return None
    client = await ctx.http()
    try:
        response = await client.get(image_url)
        if response.status_code != 200:
            return None
    except Exception:  # noqa: BLE001
        return None
    ext = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif"}.get(
        response.headers.get("content-type", "").split(";")[0], "")
    if not ext:
        return None
    path = library.item_dir(item_id) / f"cover.{ext}"
    path.write_bytes(response.content)
    return path.name


async def run_wiki(ctx: JobContext) -> None:
    params = ctx.job.params
    library = ctx.library
    lang, root_title = parse_wiki_url(params["url"])
    depth = max(0, min(int(params.get("depth", 1)), 3))
    max_articles = max(1, min(int(params.get("max_articles", 20)), 500))
    per_page = max(1, min(int(params.get("links_per_page", 10)), 100))

    summary = await fetch_summary(ctx, lang, root_title)
    item = library.new_item("wiki", summary.get("title") or root_title, params["url"],
                            author="Wikipedia contributors", site=f"{lang}.wikipedia.org",
                            description=summary.get("extract", ""))
    item.data.update(language=lang, depth=depth, max_articles=max_articles)
    cover = await save_wiki_cover(ctx, library, item.id, (summary.get("originalimage") or summary.get("thumbnail") or {}).get("source"))
    item.cover_file = cover
    library.save(item)
    ctx.job.item_id, ctx.job.title = item.id, item.title

    queue: list[tuple[str, int]] = [(root_title, 0)]
    seen: set[str] = {root_title.lower()}
    labels: list[str] = []
    number = 0
    while queue and number < max_articles:
        title, level = queue.pop(0)
        number += 1
        labels.append(str(number))
        ctx.ui.set_units(labels, dict(ctx.job.unit_state))
        ctx.ui.unit(str(number), "active")
        await ctx.pace("api", "Next article")
        try:
            article = await fetch_article(ctx, lang, title)
        except Exception as exc:  # noqa: BLE001
            ctx.ui.unit(str(number), "fail")
            ctx.ui.log(f"✗ {title}: {exc}", "error")
            continue
        seen.add(article["canonical"].lower())
        raw = article.pop("raw_html")
        library.write_chapter(item.id, number, article)
        ctx.ui.unit(str(number), "ok")
        ctx.ui.log(f"✓ {article['title']}")
        if level < depth:
            for linked in article_links(raw, per_page):
                if linked.lower() not in seen and len(queue) + number < max_articles:
                    seen.add(linked.lower())
                    queue.append((linked, level + 1))

    if not library.chapter_numbers(item.id):
        raise RuntimeError("Couldn't download any article from Wikipedia — check your internet connection and the link.")
    item = library.get(item.id)
    item.data["words"] = sum(len(" ".join(c.get("paragraphs", [])).split()) for c in library.iter_chapters(item.id))
    item.data["total"] = number
    library.save(item)
    for fmt in params.get("formats") or ["epub"]:
        path = await asyncio.to_thread(export_item, library, item.id, fmt)
        ctx.ui.log(f"✓ Built {path.name}")
    ctx.job.result = f"{ctx.job.done} Wikipedia articles saved"
