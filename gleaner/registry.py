"""Maps job kinds to runners/lanes, and implements update checks (which may enqueue new jobs)."""

from __future__ import annotations

import time
from typing import Any

from .jobs import Job, JobContext, JobManager, Runner
from .library import Item


def _runner(kind: str) -> tuple[str, Runner]:
    # Imported lazily to keep start-up fast and avoid import cycles.
    if kind == "book":
        from .modes.book import run_book
        return "browser", run_book
    if kind == "articles":
        from .modes.articles import run_articles
        return "browser", run_articles
    if kind == "wiki":
        from .modes.wiki import run_wiki
        return "network", run_wiki
    if kind == "archive":
        from .modes.archive import run_archive
        return "browser", run_archive
    if kind == "scan":
        from .modes.files import run_scan
        return "browser", run_scan
    if kind == "download_files":
        from .modes.files import run_download_files
        return "network", run_download_files
    if kind == "podcast":
        from .modes.podcast import run_podcast
        return "network", run_podcast
    if kind == "ia_item":
        from .modes.media import run_ia_item
        return "network", run_ia_item
    if kind == "mirror":
        from .modes.mirror import run_mirror
        return "browser", run_mirror
    if kind == "audiobook":
        from .tts import run_audiobook
        return "local", run_audiobook
    if kind == "check":
        return "browser", run_check
    raise ValueError(f"Unknown job kind: {kind}")


TITLES = {"book": "Book", "articles": "Articles", "wiki": "Wikipedia", "archive": "Page archive", "scan": "Find files",
          "download_files": "Download files", "podcast": "Podcast", "ia_item": "Internet Archive", "mirror": "Site mirror",
          "audiobook": "Audiobook", "check": "Check for new content"}


def submit(manager: JobManager, kind: str, params: dict[str, Any], title: str | None = None) -> Job:
    lane, runner = _runner(kind)
    label = title or params.get("url") or params.get("identifier") or TITLES.get(kind, kind)
    return manager.submit(kind, lane, label, params, runner, item_id=params.get("item_id"))


# --------------------------------------------------------------------------------------- updates


async def check_item(ctx: JobContext, item: Item) -> tuple[int, dict[str, Any] | None]:
    """Return (number of new things, params for a follow-up download job or None)."""
    library = ctx.library
    if item.kind == "book":
        from .modes.book import analyze, plan_to_item, with_retries
        from .pagekit import PageSession, find_next_link

        ps = PageSession(await ctx.browser.ensure(), ctx.ui)
        have = max(library.chapter_numbers(item.id), default=0)
        if item.data.get("mode") == "follow":
            next_url = item.data.get("next_url")
            if not next_url:
                last = next((r for r in reversed(item.data.get("refs", [])) if r["n"] == have), None)
                if last:
                    await ps.goto(last["url"])
                    next_url = find_next_link(await ps.links(), last["url"])
                    if next_url:
                        item.data["next_url"] = next_url
            new = 1 if next_url else 0
        else:
            plan = await with_retries(ctx, "contents page", lambda: analyze(ps, item.source_url), session=ps.session)
            item = plan_to_item(library, plan, item)
            new = sum(1 for r in item.data["refs"] if r["n"] > have)
        item.data["new_available"] = new
        library.save(item)
        return new, ({"url": item.source_url, "item_id": item.id, "start": have + 1, "refresh": False} if new else None)
    if item.kind == "podcast":
        from .modes.podcast import refresh_podcast

        item, new = await refresh_podcast(ctx, library, item.source_url, item)
        fresh = [f["id"] for f in item.data["files"][:new] if not f.get("saved")]
        item.data["new_available"] = len(fresh)
        library.save(item)
        return len(fresh), ({"item_id": item.id, "file_ids": fresh} if fresh else None)
    if item.kind == "articles" and item.data.get("feed"):
        from .feeds import parse_feed

        client = await ctx.http()
        response = await client.get(item.source_url)
        feed = parse_feed(response.text)
        seen = set(item.data.get("seen", []))
        new = sum(1 for e in feed.entries if e.guid not in seen)
        item.data["new_available"] = new
        library.save(item)
        return new, ({"url": item.source_url, "item_id": item.id} if new else None)
    return 0, None


async def run_check(ctx: JobContext) -> None:
    params = ctx.job.params
    library = ctx.library
    if params.get("item_ids"):
        items = [library.get(i) for i in params["item_ids"]]
    else:
        items = [i for i in library.items() if i.data.get("follow_updates")]
    ctx.ui.set_units([i.id for i in items])
    found = 0
    for index, item in enumerate(items):
        if index:
            await ctx.pace("articles", f"Next: {item.title[:40]}")
        ctx.ui.unit(item.id, "active")
        try:
            new, follow_up = await check_item(ctx, item)
        except Exception as exc:  # noqa: BLE001 - one broken site shouldn't stop the others
            ctx.ui.unit(item.id, "fail")
            ctx.ui.log(f"✗ {item.title}: {str(exc).splitlines()[0][:160]}", "error")
            continue
        ctx.ui.unit(item.id, "ok")
        found += new
        ctx.ui.log(f"✓ {item.title}: {new} new" if new else f"{item.title}: nothing new")
        if new and follow_up and (params.get("download") or item.data.get("follow_updates")):
            kind = {"book": "book", "podcast": "download_files", "articles": "articles"}[item.kind]
            submit(ctx.manager, kind, follow_up, title=item.title)
            ctx.ui.log(f"Queued download of the new {'chapters' if item.kind == 'book' else 'items'} for {item.title}")
    if not items:
        ctx.job.result = "Nothing is being followed yet — turn on “Check for new content every day” on a book, feed or podcast."
    else:
        ctx.job.result = f"{found} new across {len(items)} item(s)"
    ctx.manager.library.root.joinpath(".last_check").write_text(str(time.time()))
