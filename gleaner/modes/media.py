"""Public-domain & openly licensed media: Internet Archive and Wikimedia Commons."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

import httpx
from bs4 import BeautifulSoup

from ..filekit import classify, file_id
from ..jobs import USER_AGENT, JobContext
from ..library import Library

# Internet Archive collections that are public domain or explicitly free to share.
IA_OPEN_COLLECTIONS = ("prelinger", "feature_films", "publicdomainmovies", "opensource_movies", "librivoxaudio",
                       "oldtimeradio", "etree", "opensource_audio", "audio_bookspoetry", "georgeblood", "78rpm",
                       "classic_tv", "silent_films", "nasa", "smithsonian", "americana", "gutenberg")
IA_TYPES = {"video": "movies", "audio": "audio", "texts": "texts", "image": "image", "any": None}
IA_SKIP_FORMATS = re.compile(r"metadata|torrent|sqlite|thumbnail|item tile|spectrogram|png|jpeg thumb|"
                             r"json|xml|checksum|log|ia\b|columbia|archive bittorrent|djvu txt|abbyy|hocr|"
                             r"chocr|scandata|page numbers|cloth cover", re.I)
COMMONS_TYPES = {"image": "bitmap|drawing", "video": "video", "audio": "audio", "any": ""}


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(headers={"User-Agent": USER_AGENT}, timeout=20, follow_redirects=True)


async def ia_search(query: str, media: str = "any", open_only: bool = True, page: int = 1) -> list[dict[str, Any]]:
    q = f"({query})"
    if IA_TYPES.get(media):
        q += f" AND mediatype:({IA_TYPES[media]})"
    else:
        q += " AND mediatype:(movies OR audio OR texts OR image)"
    if open_only:
        q += (" AND (licenseurl:(*creativecommons* OR *publicdomain*) OR collection:("
              + " OR ".join(IA_OPEN_COLLECTIONS) + "))")
    params = [("q", q), ("rows", "36"), ("page", str(page)), ("output", "json"), ("sort[]", "downloads desc")]
    for field in ("identifier", "title", "mediatype", "creator", "year", "licenseurl", "downloads", "description"):
        params.append(("fl[]", field))
    async with _client() as client:
        response = await client.get("https://archive.org/advancedsearch.php", params=params)
        response.raise_for_status()
        docs = response.json().get("response", {}).get("docs", [])
    out = []
    for d in docs:
        creator = d.get("creator")
        desc = d.get("description")
        out.append({"source": "ia", "id": d["identifier"], "title": d.get("title") or d["identifier"],
                    "creator": ", ".join(creator) if isinstance(creator, list) else (creator or ""),
                    "year": d.get("year"), "type": d.get("mediatype"), "license": d.get("licenseurl") or "",
                    "downloads": d.get("downloads"),
                    "description": BeautifulSoup(" ".join(desc) if isinstance(desc, list) else (desc or ""), "lxml").get_text(" ")[:280],
                    "thumb": f"https://archive.org/services/img/{quote(d['identifier'])}",
                    "page": f"https://archive.org/details/{quote(d['identifier'])}"})
    return out


async def ia_files(identifier: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    async with _client() as client:
        response = await client.get(f"https://archive.org/metadata/{quote(identifier)}")
        response.raise_for_status()
        meta = response.json()
    if not meta or "files" not in meta:
        raise ValueError("That Internet Archive item has no downloadable files.")
    md = meta.get("metadata", {})
    license_url = md.get("licenseurl", "")
    attribution = (f"{md.get('title', identifier)} — {md.get('creator', 'Unknown creator')}\n"
                   f"Source: https://archive.org/details/{identifier}\n"
                   f"License: {license_url or 'See source page (public-domain collection)'}\n")
    files = []
    for f in meta["files"]:
        name, fmt = f.get("name", ""), f.get("format", "")
        if not name or IA_SKIP_FORMATS.search(fmt) or name.endswith(("_meta.xml", "_files.xml", ".torrent")):
            continue
        url = f"https://archive.org/download/{quote(identifier)}/{quote(name)}"
        category = classify(url) or "document"
        files.append({"id": file_id(url), "url": url, "name": name, "category": category, "format": fmt,
                      "bytes": int(f.get("size") or 0), "saved": False, "path": None, "original": f.get("source") == "original",
                      "attribution": attribution})
    files.sort(key=lambda f: (not f["original"], f["category"], f["name"]))
    return md, files


async def commons_search(query: str, media: str = "any") -> list[dict[str, Any]]:
    filetype = COMMONS_TYPES.get(media, "")
    search = f"{query} filetype:{filetype}" if filetype else query
    async with _client() as client:
        response = await client.get("https://commons.wikimedia.org/w/api.php", params={
            "action": "query", "generator": "search", "gsrnamespace": "6", "gsrsearch": search, "gsrlimit": "36",
            "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata", "iiurlwidth": "480",
            "format": "json", "formatversion": "2"})
        response.raise_for_status()
        pages = response.json().get("query", {}).get("pages", [])
    out = []
    for p in sorted(pages, key=lambda p: p.get("index", 0)):
        info = (p.get("imageinfo") or [{}])[0]
        ext = info.get("extmetadata", {})
        val = lambda k: BeautifulSoup(ext.get(k, {}).get("value", ""), "lxml").get_text(" ").strip()  # noqa: E731
        out.append({"source": "commons", "id": p["title"], "title": p["title"].removeprefix("File:"),
                    "creator": val("Artist"), "license": val("LicenseShortName"), "license_url": val("LicenseUrl"),
                    "type": info.get("mime", ""), "bytes": info.get("size", 0), "url": info.get("url"),
                    "thumb": info.get("thumburl"), "page": info.get("descriptionurl"),
                    "description": val("ImageDescription")[:280]})
    return out


def commons_collection(library: Library):  # type: ignore[no-untyped-def]
    item = library.find_by_source("media", "https://commons.wikimedia.org/")
    if item is None:
        item = library.new_item("media", "Wikimedia Commons", "https://commons.wikimedia.org/", site="commons.wikimedia.org",
                                description="Freely licensed files from Wikimedia Commons. A .license.txt file next to "
                                            "each download says how to credit it.")
        item.data.update(files=[], pace_key="api")
        library.save(item)
    return item


def commons_entry(result: dict[str, Any]) -> dict[str, Any]:
    url = result["url"]
    attribution = (f"{result['title']}\nAuthor: {result.get('creator') or 'see source page'}\n"
                   f"License: {result.get('license') or 'see source page'} {result.get('license_url') or ''}\n"
                   f"Source: {result.get('page')}\n")
    return {"id": file_id(url), "url": url, "name": result["title"], "category": classify(url) or "image",
            "bytes": result.get("bytes", 0), "saved": False, "path": None, "attribution": attribution,
            "license": result.get("license")}


async def run_ia_item(ctx: JobContext) -> None:
    """Create (or reuse) a library item for an Internet Archive identifier and download chosen files."""
    from .files import run_download_files

    params = ctx.job.params
    library = ctx.library
    identifier = params["identifier"]
    source = f"https://archive.org/details/{identifier}"
    item = library.find_by_source("media", source)
    if item is None:
        md, files = await ia_files(identifier)
        creator = md.get("creator")
        item = library.new_item("media", md.get("title", identifier) if isinstance(md.get("title"), str) else identifier,
                                source, author=", ".join(creator) if isinstance(creator, list) else (creator or ""),
                                site="archive.org",
                                description=BeautifulSoup(str(md.get("description", "")), "lxml").get_text(" ")[:1200])
        item.data.update(files=files, pace_key="api", license=md.get("licenseurl", ""))
        try:
            async with _client() as client:
                thumb = await client.get(f"https://archive.org/services/img/{quote(identifier)}")
                if thumb.status_code == 200 and thumb.headers.get("content-type", "").startswith("image/"):
                    ext = "png" if "png" in thumb.headers["content-type"] else "jpg"
                    (library.item_dir(item.id) / f"cover.{ext}").write_bytes(thumb.content)
                    item.cover_file = f"cover.{ext}"
        except httpx.HTTPError:
            pass
        library.save(item)
    ctx.job.item_id, ctx.job.title = item.id, item.title
    if not params.get("file_ids"):
        ctx.job.result = f"{len(item.data['files'])} files listed — open the item to choose which to download"
        return
    ctx.job.params["item_id"] = item.id
    await run_download_files(ctx)
