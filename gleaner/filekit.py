"""File classification and a streaming downloader (optionally using the browser's cookies)."""

from __future__ import annotations

import hashlib
import mimetypes
import os
import re
import time
from pathlib import Path
from typing import Callable
from urllib.parse import unquote, urlparse

import httpx
from playwright.async_api import BrowserContext
from playwright.async_api import Error as PlaywrightError

CATEGORIES: dict[str, set[str]] = {
    "image": {"jpg", "jpeg", "png", "gif", "webp", "avif", "svg", "bmp", "tif", "tiff", "ico", "heic"},
    "video": {"mp4", "webm", "mkv", "mov", "m4v", "avi", "ogv", "mpg", "mpeg", "3gp"},
    "audio": {"mp3", "m4a", "aac", "ogg", "oga", "opus", "flac", "wav", "mid", "midi"},
    "document": {"pdf", "epub", "mobi", "azw3", "djvu", "doc", "docx", "odt", "rtf", "txt", "md", "xls", "xlsx", "ods",
                 "csv", "tsv", "ppt", "pptx", "odp", "tex", "srt", "vtt"},
    "archive": {"zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "xz", "iso", "dmg", "apk", "exe", "msi", "deb", "rpm"},
    "data": {"json", "xml", "geojson", "kml", "gpx", "sqlite", "parquet"},
    "font": {"ttf", "otf", "woff", "woff2"},
}
EXT_TO_CATEGORY = {ext: cat for cat, exts in CATEGORIES.items() for ext in exts}
STREAM_EXTS = {"m3u8", "mpd", "ism", "f4m"}   # adaptive streams are not plain files: never collected
MIME_CATEGORY = (("image/", "image"), ("video/", "video"), ("audio/", "audio"), ("application/pdf", "document"),
                 ("application/epub", "document"), ("application/zip", "archive"))


def url_ext(url: str) -> str:
    path = unquote(urlparse(url).path)
    match = re.search(r"\.([A-Za-z0-9]{1,6})$", path)
    return match.group(1).lower() if match else ""


def classify(url: str, hint: str = "", mime: str = "") -> str | None:
    ext = url_ext(url)
    if ext in STREAM_EXTS or url.startswith(("blob:", "data:")):
        return None
    if ext in EXT_TO_CATEGORY:
        return EXT_TO_CATEGORY[ext]
    for prefix, category in MIME_CATEGORY:
        if mime.startswith(prefix):
            return category
    return hint or None


def filename_for(url: str, content_disposition: str = "", mime: str = "") -> str:
    match = re.search(r"filename\*=(?:UTF-8'')?([^;]+)|filename=\"?([^\";]+)\"?", content_disposition or "", re.I)
    name = unquote((match.group(1) or match.group(2)).strip()) if match else ""
    if not name:
        name = unquote(urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]) or "download"
    if "." not in name[-7:] and mime:
        ext = mimetypes.guess_extension(mime.split(";")[0].strip()) or ""
        name += ext
    return name


def file_id(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]


def human_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


async def browser_cookies(context: BrowserContext | None, url: str) -> httpx.Cookies:
    jar = httpx.Cookies()
    if context is None:
        return jar
    try:
        for c in await context.cookies([url]):
            jar.set(c["name"], c["value"], domain=c.get("domain", ""), path=c.get("path", "/"))
    except PlaywrightError:
        pass
    return jar


class DownloadTooLarge(Exception):
    pass


async def stream_download(
    url: str,
    dest_for_name: Callable[[str], Path],
    *,
    user_agent: str,
    cookies: httpx.Cookies | None = None,
    referer: str | None = None,
    max_bytes: int,
    progress: Callable[[str, int, int | None], None] | None = None,
    context: BrowserContext | None = None,
) -> tuple[Path, int, str]:
    """Download ``url`` to disk. Falls back to the browser's own request if the server refuses plain HTTP."""
    headers = {"User-Agent": user_agent}
    if referer:
        headers["Referer"] = referer
    async with httpx.AsyncClient(follow_redirects=True, cookies=cookies, timeout=httpx.Timeout(30.0, read=300.0)) as client:
        async with client.stream("GET", url, headers=headers) as response:
            if response.status_code in (401, 403) and context is not None:
                return await _browser_download(url, dest_for_name, context, max_bytes, referer)
            response.raise_for_status()
            mime = response.headers.get("content-type", "").split(";")[0]
            total = int(response.headers.get("content-length") or 0) or None
            if total and total > max_bytes:
                raise DownloadTooLarge(f"{human_bytes(total)} is above your size limit ({human_bytes(max_bytes)})")
            name = filename_for(str(response.url), response.headers.get("content-disposition", ""), mime)
            dest = dest_for_name(name)
            tmp = dest.with_name(dest.name + ".part")
            written = 0
            last = 0.0
            with tmp.open("wb") as handle:
                async for chunk in response.aiter_bytes(1 << 16):
                    handle.write(chunk)
                    written += len(chunk)
                    if written > max_bytes:
                        handle.close()
                        tmp.unlink(missing_ok=True)
                        raise DownloadTooLarge(f"file is larger than your size limit ({human_bytes(max_bytes)})")
                    if progress and time.monotonic() - last > 0.5:
                        progress(name, written, total)
                        last = time.monotonic()
            os.replace(tmp, dest)
            if progress:
                progress(name, written, total)
            return dest, written, mime


async def _browser_download(url: str, dest_for_name: Callable[[str], Path], context: BrowserContext,
                            max_bytes: int, referer: str | None) -> tuple[Path, int, str]:
    limit = min(max_bytes, 512 * 1024 * 1024)
    headers = {"Referer": referer} if referer else None
    response = await context.request.get(url, headers=headers, timeout=300_000, max_redirects=10)
    if not response.ok:
        raise httpx.HTTPStatusError(f"HTTP {response.status}", request=httpx.Request("GET", url),
                                    response=httpx.Response(response.status))
    body = await response.body()
    if len(body) > limit:
        raise DownloadTooLarge("file is too large to fetch through the browser")
    mime = (response.headers.get("content-type") or "").split(";")[0]
    dest = dest_for_name(filename_for(url, response.headers.get("content-disposition", ""), mime))
    dest.write_bytes(body)
    return dest, len(body), mime
