"""Tiny RSS/Atom parser (stdlib only) used by the article digest and podcast modes."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Any

NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "content": "http://purl.org/rss/1.0/modules/content/",
    "itunes": "http://www.itunes.com/dtds/podcast-1.0.dtd",
    "media": "http://search.yahoo.com/mrss/",
    "dc": "http://purl.org/dc/elements/1.1/",
}


@dataclass
class FeedEntry:
    title: str
    link: str
    guid: str
    published: str = ""
    timestamp: float = 0.0
    summary: str = ""
    content_html: str = ""
    enclosure_url: str = ""
    enclosure_type: str = ""
    enclosure_length: int = 0
    duration: str = ""
    image: str = ""


@dataclass
class Feed:
    title: str
    link: str = ""
    description: str = ""
    author: str = ""
    image: str = ""
    entries: list[FeedEntry] = field(default_factory=list)

    @property
    def is_podcast(self) -> bool:
        audio = sum(1 for e in self.entries if e.enclosure_type.startswith(("audio", "video"))
                    or re.search(r"\.(mp3|m4a|aac|ogg|opus|mp4|m4v)(\?|$)", e.enclosure_url, re.I))
        return bool(self.entries) and audio >= max(1, len(self.entries) // 2)


def looks_like_feed(text: str) -> bool:
    head = text[:2000].lstrip().lower()
    return head.startswith("<?xml") and ("<rss" in head or "<feed" in head or "<rdf" in text[:4000].lower()) \
        or head.startswith(("<rss", "<feed"))


def _first(*elements: ET.Element | None) -> ET.Element | None:
    """ElementTree elements without children are falsy, so ``a or b`` is unsafe — use this instead."""
    for el in elements:
        if el is not None:
            return el
    return None


def _text(el: ET.Element | None) -> str:
    return (el.text or "").strip() if el is not None else ""


def _ts(value: str) -> float:
    if not value:
        return 0.0
    try:
        return parsedate_to_datetime(value).timestamp()
    except (TypeError, ValueError, IndexError):
        pass
    from datetime import datetime

    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def parse_feed(xml_text: str) -> Feed:
    try:
        root = ET.fromstring(xml_text.encode("utf-8") if isinstance(xml_text, str) else xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"That address isn't a valid RSS/Atom feed ({exc}).") from exc
    tag = root.tag.split("}")[-1].lower()
    if tag == "feed":  # Atom
        feed = Feed(title=_text(root.find("atom:title", NS)), description=_text(root.find("atom:subtitle", NS)),
                    author=_text(root.find("atom:author/atom:name", NS)))
        link = _first(root.find("atom:link[@rel='alternate']", NS), root.find("atom:link", NS))
        feed.link = link.get("href", "") if link is not None else ""
        for e in root.findall("atom:entry", NS):
            link_el = _first(e.find("atom:link[@rel='alternate']", NS), e.find("atom:link", NS))
            enc = e.find("atom:link[@rel='enclosure']", NS)
            published = _text(e.find("atom:published", NS)) or _text(e.find("atom:updated", NS))
            content = e.find("atom:content", NS)
            feed.entries.append(FeedEntry(
                title=_text(e.find("atom:title", NS)) or "Untitled",
                link=link_el.get("href", "") if link_el is not None else "",
                guid=_text(e.find("atom:id", NS)) or (link_el.get("href", "") if link_el is not None else ""),
                published=published, timestamp=_ts(published),
                summary=_text(e.find("atom:summary", NS)),
                content_html=(content.text or "") if content is not None else "",
                enclosure_url=enc.get("href", "") if enc is not None else "",
                enclosure_type=enc.get("type", "") if enc is not None else "",
                enclosure_length=int(enc.get("length", "0") or 0) if enc is not None and (enc.get("length", "0") or "0").isdigit() else 0,
            ))
        return feed

    channel = root.find("channel")
    if channel is None:
        raise ValueError("That address isn't a valid RSS/Atom feed.")
    image = channel.find("itunes:image", NS)
    feed = Feed(title=_text(channel.find("title")) or "Untitled feed", link=_text(channel.find("link")),
                description=_text(channel.find("description")),
                author=_text(channel.find("itunes:author", NS)) or _text(channel.find("managingEditor")),
                image=(image.get("href", "") if image is not None else "") or _text(channel.find("image/url")))
    items = channel.findall("item") + root.findall("{http://purl.org/rss/1.0/}item")
    for e in items:
        enc = e.find("enclosure")
        media = e.find("media:content", NS)
        published = _text(e.find("pubDate")) or _text(e.find("dc:date", NS))
        item_image = e.find("itunes:image", NS)
        length = (enc.get("length", "0") if enc is not None else "0") or "0"
        feed.entries.append(FeedEntry(
            title=_text(e.find("title")) or "Untitled",
            link=_text(e.find("link")),
            guid=_text(e.find("guid")) or _text(e.find("link")) or (enc.get("url", "") if enc is not None else ""),
            published=published, timestamp=_ts(published),
            summary=_text(e.find("description")),
            content_html=_text(e.find("content:encoded", NS)),
            enclosure_url=(enc.get("url", "") if enc is not None else "") or (media.get("url", "") if media is not None else ""),
            enclosure_type=(enc.get("type", "") if enc is not None else "") or (media.get("type", "") if media is not None else ""),
            enclosure_length=int(length) if length.isdigit() else 0,
            duration=_text(e.find("itunes:duration", NS)),
            image=item_image.get("href", "") if item_image is not None else "",
        ))
    return feed


def entry_dict(e: FeedEntry) -> dict[str, Any]:
    return {"title": e.title, "link": e.link, "guid": e.guid, "published": e.published, "timestamp": e.timestamp,
            "url": e.enclosure_url, "type": e.enclosure_type, "bytes": e.enclosure_length, "duration": e.duration}
