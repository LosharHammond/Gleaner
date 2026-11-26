"""Discover: search many open sources at once and play/read results inside Gleaner.

Every source here is an official, public API. Results are normalised to one shape::

    {source, kind, title, creator, thumb, date, duration, page,
     play: {type: iframe|video|audio|image|read|podcast, src?, ratio?, read?: {...}},
     save: {action: ..., ...} | None, license}

Streaming platforms (YouTube, PeerTube, Dailymotion, TikTok, …) are played with their own embedded
players — Gleaner never copies those streams. Downloads are offered only where the source allows it.
"""

from __future__ import annotations

import re
from typing import Any, Awaitable, Callable
from urllib.parse import quote, urlparse

import httpx
from bs4 import BeautifulSoup

from .jobs import USER_AGENT

Result = dict[str, Any]
SearchFn = Callable[[str, dict[str, Any]], Awaitable[list[Result]]]


def _client(timeout: float = 15) -> httpx.AsyncClient:
    return httpx.AsyncClient(headers={"User-Agent": USER_AGENT}, timeout=timeout, follow_redirects=True)


def _text(html: str | None, limit: int = 280) -> str:
    if not html:
        return ""
    return re.sub(r"\s+", " ", BeautifulSoup(html, "lxml").get_text(" ")).strip()[:limit]


def _duration(seconds: Any) -> str:
    try:
        s = int(float(seconds))
    except (TypeError, ValueError):
        return ""
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


# --------------------------------------------------------------------------------------- video


async def youtube(q: str, settings: dict[str, Any]) -> list[Result]:
    key = (settings.get("youtube_api_key") or "").strip()
    if not key:
        raise NeedsKey("Add a free YouTube API key in Settings to include YouTube.")
    async with _client() as c:
        r = await c.get("https://www.googleapis.com/youtube/v3/search", params={
            "part": "snippet", "q": q, "type": "video", "maxResults": "18", "safeSearch": "moderate",
            "videoEmbeddable": "true", "key": key})
        if r.status_code in (400, 403):
            raise NeedsKey("YouTube refused the API key — check it in Settings (and that YouTube Data API v3 is enabled).")
        r.raise_for_status()
        items = r.json().get("items", [])
    out = []
    for it in items:
        vid, sn = it["id"].get("videoId"), it.get("snippet", {})
        if not vid:
            continue
        out.append({"source": "youtube", "kind": "video", "title": BeautifulSoup(sn.get("title", ""), "lxml").get_text(),
                    "creator": sn.get("channelTitle", ""), "thumb": (sn.get("thumbnails", {}).get("medium") or {}).get("url"),
                    "date": (sn.get("publishedAt") or "")[:10], "page": f"https://www.youtube.com/watch?v={vid}",
                    "description": _text(sn.get("description")),
                    "play": {"type": "iframe", "src": f"https://www.youtube-nocookie.com/embed/{vid}?autoplay=1&rel=0", "ratio": "16/9"},
                    "save": {"action": "link"}})
    return out


async def peertube(q: str, settings: dict[str, Any]) -> list[Result]:
    async with _client() as c:
        r = await c.get("https://sepiasearch.org/api/v1/search/videos",
                        params={"search": q, "count": "18", "sort": "-match", "nsfw": "false"})
        r.raise_for_status()
        data = r.json().get("data", [])
    out = []
    for v in data:
        host = (v.get("account") or {}).get("host") or urlparse(v.get("url", "")).hostname or ""
        embed = v.get("embedUrl") or (f"https://{host}{v['embedPath']}" if v.get("embedPath") else None)
        if not embed:
            continue
        out.append({"source": "peertube", "kind": "video", "title": v.get("name", ""), "creator": (v.get("channel") or {}).get("displayName", ""),
                    "thumb": v.get("thumbnailUrl") or (f"https://{host}{v['thumbnailPath']}" if v.get("thumbnailPath") else None),
                    "duration": _duration(v.get("duration")), "date": (v.get("publishedAt") or "")[:10], "page": v.get("url"),
                    "description": _text(v.get("description")), "license": ((v.get("licence") or {}).get("label") or ""),
                    "play": {"type": "iframe", "src": embed + ("&" if "?" in embed else "?") + "autoplay=1", "ratio": "16/9"},
                    "save": {"action": "peertube", "host": host, "uuid": v.get("uuid")}})
    return out


async def dailymotion(q: str, settings: dict[str, Any]) -> list[Result]:
    async with _client() as c:
        r = await c.get("https://api.dailymotion.com/videos", params={
            "search": q, "limit": "18", "family_filter": "true",
            "fields": "id,title,owner.screenname,thumbnail_360_url,duration,created_time,url,allow_embed"})
        r.raise_for_status()
        items = r.json().get("list", [])
    return [{"source": "dailymotion", "kind": "video", "title": v.get("title", ""), "creator": v.get("owner.screenname", ""),
             "thumb": v.get("thumbnail_360_url"), "duration": _duration(v.get("duration")), "page": v.get("url"),
             "play": {"type": "iframe", "src": f"https://www.dailymotion.com/embed/video/{v['id']}?autoplay=1", "ratio": "16/9"},
             "save": {"action": "link"}} for v in items if v.get("allow_embed", True)]


async def archive(q: str, settings: dict[str, Any]) -> list[Result]:
    from .modes.media import ia_search

    out = []
    for r in await ia_search(q, "any", True):
        kind = {"movies": "video", "audio": "audio", "texts": "book", "image": "image"}.get(r["type"], "video")
        out.append({"source": "archive", "kind": kind, "title": r["title"], "creator": r["creator"], "thumb": r["thumb"],
                    "date": str(r.get("year") or ""), "page": r["page"], "description": r["description"],
                    "license": "Public domain" if "publicdomain" in r["license"] else (r["license"] or "Public-domain collection"),
                    "play": {"type": "iframe", "src": f"https://archive.org/embed/{quote(r['id'])}", "ratio": "4/3" if kind == "book" else "16/9"},
                    "save": {"action": "ia_item", "identifier": r["id"]}})
    return out


# --------------------------------------------------------------------------------------- audio


async def podcasts(q: str, settings: dict[str, Any]) -> list[Result]:
    from .modes.podcast import search_podcasts

    return [{"source": "podcasts", "kind": "podcast", "title": p["title"], "creator": p["author"], "thumb": p["image"],
             "description": " · ".join(x for x in (p.get("genre"), f"{p['episodes']} episodes" if p.get("episodes") else "") if x),
             "page": p["feed_url"], "play": {"type": "podcast", "src": p["feed_url"]},
             "save": {"action": "podcast", "url": p["feed_url"]}} for p in await search_podcasts(q)]


async def radio(q: str, settings: dict[str, Any]) -> list[Result]:
    async with _client() as c:
        r = await c.get("https://all.api.radio-browser.info/json/stations/search", params={
            "name": q, "limit": "18", "hidebroken": "true", "order": "clickcount", "reverse": "true"})
        if r.status_code >= 400:  # the "all" alias occasionally fails; try a fixed mirror
            r = await c.get("https://de1.api.radio-browser.info/json/stations/search", params={
                "name": q, "limit": "18", "hidebroken": "true", "order": "clickcount", "reverse": "true"})
        r.raise_for_status()
        stations = r.json()
    return [{"source": "radio", "kind": "radio", "title": s.get("name", "").strip(), "creator": s.get("country", ""),
             "thumb": s.get("favicon") or None, "description": ", ".join((s.get("tags") or "").split(",")[:4]),
             "page": s.get("homepage") or s.get("url_resolved"),
             "play": {"type": "audio", "src": s.get("url_resolved") or s.get("url"), "live": True},
             "save": {"action": "link"}} for s in stations if (s.get("url_resolved") or s.get("url", "")).startswith("https")]


async def openverse_audio(q: str, settings: dict[str, Any]) -> list[Result]:
    return await _openverse(q, "audio")


async def openverse_images(q: str, settings: dict[str, Any]) -> list[Result]:
    return await _openverse(q, "images")


async def _openverse(q: str, kind: str) -> list[Result]:
    async with _client() as c:
        r = await c.get(f"https://api.openverse.org/v1/{kind}/", params={"q": q, "page_size": "18", "mature": "false"})
        r.raise_for_status()
        results = r.json().get("results", [])
    out = []
    for x in results:
        lic = f"CC {x.get('license', '').upper()} {x.get('license_version') or ''}".strip() if x.get("license") not in ("pdm", "cc0") else (
            "Public domain" if x.get("license") == "pdm" else "CC0 (public domain)")
        attribution = (f"{x.get('title') or 'Untitled'}\nCreator: {x.get('creator') or 'unknown'}\nLicense: {lic} "
                       f"{x.get('license_url') or ''}\nSource: {x.get('foreign_landing_url') or ''}\n")
        out.append({"source": "openverse", "kind": "audio" if kind == "audio" else "image", "title": x.get("title") or "Untitled",
                    "creator": x.get("creator") or "", "thumb": x.get("thumbnail") or (x.get("url") if kind == "images" else None),
                    "duration": _duration((x.get("duration") or 0) / 1000) if kind == "audio" and x.get("duration") else "",
                    "page": x.get("foreign_landing_url"), "license": lic,
                    "play": {"type": "audio" if kind == "audio" else "image", "src": x.get("url")},
                    "save": {"action": "file", "url": x.get("url"), "name": x.get("title"), "attribution": attribution,
                             "collection": "Openverse"}})
    return out


# --------------------------------------------------------------------------------------- read


async def wikipedia(q: str, settings: dict[str, Any]) -> list[Result]:
    lang = (settings.get("discover_language") or "en").strip() or "en"
    async with _client() as c:
        r = await c.get(f"https://{lang}.wikipedia.org/w/rest.php/v1/search/page", params={"q": q, "limit": "12"})
        r.raise_for_status()
        pages = r.json().get("pages", [])
    out = []
    for p in pages:
        thumb = (p.get("thumbnail") or {}).get("url")
        page = f"https://{lang}.wikipedia.org/wiki/{quote(p['key'])}"
        out.append({"source": "wikipedia", "kind": "article", "title": p.get("title", ""), "creator": "Wikipedia",
                    "thumb": ("https:" + thumb) if thumb and thumb.startswith("//") else thumb,
                    "description": p.get("description") or _text(p.get("excerpt")), "page": page, "license": "CC BY-SA 4.0",
                    "play": {"type": "read", "read": {"type": "wiki", "lang": lang, "title": p["key"]}},
                    "save": {"action": "wiki", "url": page}})
    return out


async def gutenberg(q: str, settings: dict[str, Any]) -> list[Result]:
    async with _client(20) as c:
        r = await c.get("https://gutendex.com/books", params={"search": q})
        r.raise_for_status()
        books = r.json().get("results", [])[:18]
    out = []
    for b in books:
        f = b.get("formats", {})
        epub = f.get("application/epub+zip")
        out.append({"source": "gutenberg", "kind": "book", "title": b.get("title", ""),
                    "creator": "; ".join(a.get("name", "") for a in b.get("authors", [])), "thumb": f.get("image/jpeg"),
                    "description": f"{b.get('download_count', 0):,} downloads", "page": f"https://www.gutenberg.org/ebooks/{b['id']}",
                    "license": "Public domain (US)",
                    "play": {"type": "read", "read": {"type": "gutenberg", "id": b["id"]}},
                    "save": {"action": "file", "url": epub, "name": f"{b.get('title', 'book')[:80]}.epub", "collection": "Project Gutenberg",
                             "attribution": f"{b.get('title')} — Project Gutenberg ebook #{b['id']}\nhttps://www.gutenberg.org/ebooks/{b['id']}\n"}
                    if epub else None})
    return out


async def news(q: str, settings: dict[str, Any]) -> list[Result]:
    async with _client(25) as c:
        r = await c.get("https://api.gdeltproject.org/api/v2/doc/doc", params={
            "query": q, "mode": "ArtList", "format": "json", "maxrecords": "24", "sort": "DateDesc", "timespan": "1w"})
        r.raise_for_status()
        try:
            articles = r.json().get("articles", [])
        except ValueError:  # GDELT answers plain text for invalid/too-short queries
            return []
    out = []
    seen: set[str] = set()
    for a in articles:
        title = (a.get("title") or "").strip()
        if not title or title.lower() in seen:
            continue
        seen.add(title.lower())
        d = a.get("seendate", "")
        out.append({"source": "news", "kind": "article", "title": title, "creator": a.get("domain", ""),
                    "thumb": a.get("socialimage") or None, "date": f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) >= 8 else "",
                    "description": a.get("language", ""), "page": a.get("url"),
                    "play": {"type": "read", "read": {"type": "web", "url": a.get("url")}},
                    "save": {"action": "article", "url": a.get("url")}})
    return out


# --------------------------------------------------------------------------------------- look


async def commons(q: str, settings: dict[str, Any]) -> list[Result]:
    from .modes.media import commons_search

    out = []
    for r in await commons_search(q, "any"):
        mime = r.get("type") or ""
        kind = "video" if mime.startswith("video") else "audio" if mime.startswith("audio") else "image"
        out.append({"source": "commons", "kind": kind, "title": r["title"], "creator": r["creator"], "thumb": r["thumb"],
                    "page": r["page"], "license": r["license"], "description": r["description"],
                    "play": {"type": kind, "src": r["url"]}, "save": {"action": "commons", "result": r}})
    return out


class NeedsKey(Exception):
    """The source needs a (free) key the user hasn't added yet."""


SOURCES: dict[str, dict[str, Any]] = {
    "youtube": {"label": "YouTube", "group": "watch", "fn": youtube, "note": "Plays in YouTube's own player. Needs a free API key."},
    "peertube": {"label": "PeerTube", "group": "watch", "fn": peertube, "note": "Open, community-run video network."},
    "archive": {"label": "Internet Archive", "group": "watch", "fn": archive, "note": "Public-domain films, radio, concerts and books."},
    "dailymotion": {"label": "Dailymotion", "group": "watch", "fn": dailymotion, "note": "Plays in Dailymotion's player."},
    "podcasts": {"label": "Podcasts", "group": "listen", "fn": podcasts, "note": "Every podcast in Apple's public directory."},
    "radio": {"label": "Live radio", "group": "listen", "fn": radio, "note": "30,000+ internet radio stations (radio-browser.info)."},
    "openverse_audio": {"label": "Openverse sounds", "group": "listen", "fn": openverse_audio, "note": "Creative Commons music and sounds."},
    "wikipedia": {"label": "Wikipedia", "group": "read", "fn": wikipedia, "note": "Read articles here; save them as books."},
    "gutenberg": {"label": "Project Gutenberg", "group": "read", "fn": gutenberg, "note": "75,000+ free public-domain books."},
    "news": {"label": "News", "group": "read", "fn": news, "note": "Worldwide news from the last week (GDELT)."},
    "commons": {"label": "Wikimedia Commons", "group": "look", "fn": commons, "note": "Freely licensed photos, video and sound."},
    "openverse_images": {"label": "Openverse images", "group": "look", "fn": openverse_images, "note": "Creative Commons images."},
}


async def search(source: str, q: str, settings: dict[str, Any]) -> list[Result]:
    if source not in SOURCES:
        raise KeyError(source)
    return await SOURCES[source]["fn"](q, settings)


# --------------------------------------------------------------------------------------- reading


async def read_wiki(lang: str, title: str) -> dict[str, Any]:
    from .htmlkit import sanitize_html

    async with _client() as c:
        r = await c.get(f"https://{lang}.wikipedia.org/w/api.php", params={
            "action": "parse", "page": title, "prop": "text|displaytitle", "format": "json", "formatversion": "2",
            "redirects": "1", "disableeditsection": "1", "disabletoc": "1"})
        r.raise_for_status()
        p = r.json()["parse"]
    return {"title": BeautifulSoup(p.get("displaytitle") or p["title"], "lxml").get_text(),
            "html": sanitize_html(p["text"], f"https://{lang}.wikipedia.org/wiki/", wiki=True),
            "source": f"https://{lang}.wikipedia.org/wiki/{quote(p['title'].replace(' ', '_'))}",
            "credit": "From Wikipedia, under CC BY-SA 4.0."}


async def read_gutenberg(book_id: int) -> dict[str, Any]:
    from .htmlkit import sanitize_html

    async with _client(30) as c:
        meta = (await c.get(f"https://gutendex.com/books/{int(book_id)}")).json()
        formats = meta.get("formats", {})
        url = next((formats[k] for k in formats if k.startswith("text/html")), None)
        if url:
            html = sanitize_html((await c.get(url)).text, url)
        else:
            url = next((formats[k] for k in formats if k.startswith("text/plain")), None)
            if not url:
                raise ValueError("This book has no readable text version.")
            text = (await c.get(url)).text
            html = "".join(f"<p>{BeautifulSoup(p, 'lxml').get_text()}</p>" for p in re.split(r"\n\s*\n", text) if p.strip())
    return {"title": meta.get("title", "Book"), "html": html, "source": f"https://www.gutenberg.org/ebooks/{int(book_id)}",
            "credit": "A public-domain ebook from Project Gutenberg."}


# --------------------------------------------------------------------------------------- pasted links → official players

EMBEDS: list[tuple[re.Pattern[str], Callable[[re.Match[str], str], dict[str, Any]]]] = [
    (re.compile(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|embed/|live/)|youtu\.be/)([\w-]{11})"),
     lambda m, u: {"provider": "YouTube", "src": f"https://www.youtube-nocookie.com/embed/{m.group(1)}?autoplay=1&rel=0",
                   "ratio": "9/16" if "/shorts/" in u else "16/9", "oembed": f"https://www.youtube.com/oembed?format=json&url={quote(u, safe='')}"}),
    (re.compile(r"tiktok\.com/.*/video/(\d+)|tiktok\.com/player/v1/(\d+)"),
     lambda m, u: {"provider": "TikTok", "src": f"https://www.tiktok.com/player/v1/{m.group(1) or m.group(2)}?autoplay=1&description=1&music_info=1",
                   "ratio": "9/16", "oembed": f"https://www.tiktok.com/oembed?url={quote(u, safe='')}"}),
    (re.compile(r"vimeo\.com/(?:video/)?(\d+)"),
     lambda m, u: {"provider": "Vimeo", "src": f"https://player.vimeo.com/video/{m.group(1)}?autoplay=1", "ratio": "16/9",
                   "oembed": f"https://vimeo.com/api/oembed.json?url={quote(u, safe='')}"}),
    (re.compile(r"open\.spotify\.com/(?:intl-\w+/)?(track|album|playlist|episode|show|artist)/(\w+)"),
     lambda m, u: {"provider": "Spotify", "src": f"https://open.spotify.com/embed/{m.group(1)}/{m.group(2)}", "ratio": "audio",
                   "oembed": f"https://open.spotify.com/oembed?url={quote(u, safe='')}"}),
    (re.compile(r"soundcloud\.com/[\w-]+/[\w-]+"),
     lambda m, u: {"provider": "SoundCloud", "src": f"https://w.soundcloud.com/player/?url={quote(u, safe='')}&auto_play=true&visual=true",
                   "ratio": "audio", "oembed": f"https://soundcloud.com/oembed?format=json&url={quote(u, safe='')}"}),
    (re.compile(r"instagram\.com/(?:[\w.]+/)?(p|reel|tv)/([\w-]+)"),
     lambda m, u: {"provider": "Instagram", "src": f"https://www.instagram.com/{m.group(1)}/{m.group(2)}/embed", "ratio": "4/5"}),
    (re.compile(r"(?:twitter|x)\.com/\w+/status/(\d+)"),
     lambda m, u: {"provider": "X", "src": f"https://platform.twitter.com/embed/Tweet.html?id={m.group(1)}", "ratio": "4/5"}),
    (re.compile(r"dailymotion\.com/video/(\w+)|dai\.ly/(\w+)"),
     lambda m, u: {"provider": "Dailymotion", "src": f"https://www.dailymotion.com/embed/video/{m.group(1) or m.group(2)}?autoplay=1", "ratio": "16/9"}),
    (re.compile(r"twitch\.tv/videos/(\d+)"),
     lambda m, u: {"provider": "Twitch", "src": f"https://player.twitch.tv/?video={m.group(1)}&parent=127.0.0.1&parent=localhost", "ratio": "16/9"}),
    (re.compile(r"twitch\.tv/([\w]+)/?$"),
     lambda m, u: {"provider": "Twitch", "src": f"https://player.twitch.tv/?channel={m.group(1)}&parent=127.0.0.1&parent=localhost", "ratio": "16/9"}),
]


async def embed_for(url: str) -> Result | None:
    """Turn a link from a streaming/social platform into a playable card using its official embed player."""
    for pattern, build in EMBEDS:
        m = pattern.search(url)
        if not m:
            continue
        info = build(m, url)
        card: Result = {"source": info["provider"].lower(), "kind": "audio" if info["ratio"] == "audio" else "video",
                        "title": f"{info['provider']} link", "creator": "", "thumb": None, "page": url,
                        "play": {"type": "iframe", "src": info["src"], "ratio": info["ratio"]}, "save": {"action": "link"},
                        "provider": info["provider"]}
        if info.get("oembed"):
            try:
                async with _client(8) as c:
                    r = await c.get(info["oembed"])
                    if r.status_code == 200:
                        o = r.json()
                        card.update(title=o.get("title") or card["title"], creator=o.get("author_name") or "",
                                    thumb=o.get("thumbnail_url"))
            except (httpx.HTTPError, ValueError):
                pass
        return card
    return None


async def peertube_download(host: str, uuid: str) -> dict[str, Any] | None:
    """PeerTube uploaders can allow downloads; return the best file if they did."""
    async with _client() as c:
        r = await c.get(f"https://{host}/api/v1/videos/{uuid}")
        r.raise_for_status()
        v = r.json()
    if not v.get("downloadEnabled", False):
        return None
    files = list(v.get("files") or [])
    for playlist in v.get("streamingPlaylists") or []:
        files += playlist.get("files") or []
    files = [f for f in files if f.get("fileDownloadUrl")]
    if not files:
        return None
    best = sorted(files, key=lambda f: abs(((f.get("resolution") or {}).get("id") or 0) - 720))[0]
    return {"url": best["fileDownloadUrl"], "name": f"{v.get('name', 'video')[:80]}.mp4", "bytes": best.get("size", 0),
            "attribution": f"{v.get('name')}\nBy: {(v.get('account') or {}).get('displayName', '')}\n"
                           f"License: {(v.get('licence') or {}).get('label', 'see source')}\nSource: {v.get('url') or ''}\n"}


def source_list(settings: dict[str, Any]) -> list[dict[str, Any]]:
    enabled = settings.get("discover_sources") or {}
    out = []
    for sid, s in SOURCES.items():
        out.append({"id": sid, "label": s["label"], "group": s["group"], "note": s["note"],
                    "enabled": enabled.get(sid, True),
                    "needs_key": sid == "youtube" and not (settings.get("youtube_api_key") or "").strip()})
    return out

