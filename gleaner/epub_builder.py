"""EPUB compilation for downloaded WTR-LAB chapters.

This module has no browser dependencies, so it can be used on its own
(e.g. ``python scraper.py --url ... --compile-only``) to rebuild an EPUB
from chapters that are already on disk.
"""

from __future__ import annotations

import html
import io
import os
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from ebooklib import epub

# Characters that are not allowed in XML 1.0 documents (control chars, lone surrogates, non-characters).
_INVALID_XML_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff￾￿]")

# Chapters are grouped into collapsible sections in the TOC once a book exceeds this size.
_TOC_GROUP_THRESHOLD = 150
_TOC_GROUP_SIZE = 100

_STYLE = """
@namespace epub "http://www.idpf.org/2007/ops";
html, body { margin: 0; padding: 0; }
body { font-family: Georgia, "Times New Roman", serif; line-height: 1.55; margin: 0 4%; }
h1, h2 { font-family: "Helvetica Neue", Arial, sans-serif; line-height: 1.25; page-break-after: avoid; }
h1.book-title { text-align: center; margin-top: 30%; font-size: 1.8em; }
p.book-author { text-align: center; font-style: italic; margin-top: 1em; }
p.book-source { text-align: center; font-size: 0.75em; color: #666; margin-top: 2em; word-break: break-all; }
div.book-description { margin-top: 3em; font-size: 0.95em; }
h2.chapter-title { font-size: 1.3em; margin: 1.5em 0 1.2em 0; text-align: left; }
p { margin: 0 0 0.85em 0; text-indent: 0; text-align: justify; }
li { margin-bottom: 0.3em; }
blockquote { margin: 1em 1.5em; font-style: italic; }
pre, code { font-family: monospace; font-size: 0.9em; white-space: pre-wrap; }
table { border-collapse: collapse; margin: 1em 0; font-size: 0.9em; }
td, th { border: 1px solid #ccc; padding: 0.25em 0.5em; }
"""


@dataclass
class EpubChapter:
    """One chapter ready for EPUB output."""

    number: int
    title: str
    paragraphs: list[str]
    html: str | None = None  # optional pre-sanitised XHTML fragment (see htmlkit.sanitize_html)
    plain_title: bool = False  # True: heading is the title as-is (articles, wiki pages), no "Chapter N:" prefix

    @property
    def heading(self) -> str:
        return (self.title or "Untitled") if self.plain_title else display_title(self.number, self.title)


@dataclass
class EpubMetadata:
    """Book-level metadata written into the OPF package."""

    title: str
    author: str = "Unknown"
    language: str = "en"
    description: str = ""
    source_url: str = ""
    identifier: str | None = None
    tags: list[str] = field(default_factory=list)


def display_title(number: int, title: str | None) -> str:
    """Return a heading that always contains the chapter number exactly once (number 0 = untitled section)."""
    clean = (title or "").strip()
    if number <= 0:
        return clean or "Untitled"
    if not clean:
        return f"Chapter {number}"
    if re.search(rf"(?<!\d){number}(?!\d)", clean):
        return clean
    return f"Chapter {number}: {clean}"


def clean_xml_text(value: str) -> str:
    """Strip characters that would make the XHTML invalid, then escape it."""
    return html.escape(_INVALID_XML_RE.sub("", value), quote=False)


def detect_image_type(data: bytes) -> tuple[str, str] | None:
    """Return ``(extension, media_type)`` from magic bytes, or ``None`` if unknown."""
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg", "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png", "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif", "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    return None


def normalise_cover(data: bytes) -> tuple[bytes, str] | None:
    """Return ``(bytes, extension)`` in an EPUB-friendly format.

    WebP is not a core EPUB media type, so it is converted to JPEG when Pillow
    is installed. Unknown formats are rejected.
    """
    kind = detect_image_type(data)
    if kind is None:
        return None
    ext, _media = kind
    if ext == "webp":
        try:
            from PIL import Image  # type: ignore[import-not-found]
        except ImportError:
            return data, ext
        with Image.open(io.BytesIO(data)) as img:
            buf = io.BytesIO()
            img.convert("RGB").save(buf, format="JPEG", quality=90)
            return buf.getvalue(), "jpg"
    return data, ext


def _chapter_body(chapter: EpubChapter) -> str:
    heading = clean_xml_text(chapter.heading)
    if chapter.html:
        return f'<h2 class="chapter-title">{heading}</h2>\n{chapter.html}'
    paragraphs = "\n".join(f"<p>{clean_xml_text(p)}</p>" for p in chapter.paragraphs if p.strip())
    return f'<h2 class="chapter-title">{heading}</h2>\n{paragraphs}'


def _title_page_body(meta: EpubMetadata) -> str:
    parts = [
        f'<h1 class="book-title">{clean_xml_text(meta.title)}</h1>',
        f'<p class="book-author">{clean_xml_text(meta.author)}</p>',
    ]
    if meta.description.strip():
        desc = "\n".join(
            f"<p>{clean_xml_text(line)}</p>" for line in meta.description.splitlines() if line.strip()
        )
        parts.append(f'<div class="book-description">{desc}</div>')
    if meta.source_url:
        parts.append(f'<p class="book-source">Source: {clean_xml_text(meta.source_url)}</p>')
    return "\n".join(parts)


def build_epub(
    meta: EpubMetadata,
    chapters: Sequence[EpubChapter],
    output_path: Path,
    cover: bytes | None = None,
) -> Path:
    """Build an EPUB 3 file (with EPUB 2 NCX for older readers) and return its path."""
    if not chapters:
        raise ValueError("Cannot build an EPUB with no chapters.")

    ordered = sorted(chapters, key=lambda c: c.number)
    book = epub.EpubBook()
    identifier = meta.identifier or f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, meta.source_url or meta.title)}"
    book.set_identifier(identifier)
    book.set_title(meta.title)
    book.set_language(meta.language)
    book.add_author(meta.author or "Unknown")
    if meta.description:
        book.add_metadata("DC", "description", _INVALID_XML_RE.sub("", meta.description))
    if meta.source_url:
        book.add_metadata("DC", "source", meta.source_url)
    for tag in meta.tags:
        book.add_metadata("DC", "subject", tag)

    css = epub.EpubItem(uid="style_main", file_name="style/main.css", media_type="text/css", content=_STYLE)
    book.add_item(css)

    has_cover = False
    if cover:
        normalised = normalise_cover(cover)
        if normalised is not None:
            data, ext = normalised
            book.set_cover(f"images/cover.{ext}", data, create_page=True)
            cover_page = book.get_item_with_id("cover")
            if cover_page is not None:
                cover_page.is_linear = True  # first page in reading order (non-linear pages must be linked)
            has_cover = True

    title_page = epub.EpubHtml(title="Title Page", file_name="title.xhtml", lang=meta.language, uid="titlepage")
    title_page.content = _title_page_body(meta)
    title_page.add_item(css)
    book.add_item(title_page)

    items: list[epub.EpubHtml] = []
    for chapter in ordered:
        item = epub.EpubHtml(
            title=chapter.heading,
            file_name=f"chapter_{chapter.number:05d}.xhtml",
            lang=meta.language,
            uid=f"chapter_{chapter.number:05d}",
        )
        item.content = _chapter_body(chapter)
        item.add_item(css)
        book.add_item(item)
        items.append(item)

    toc: list[object] = [epub.Link("title.xhtml", "Title Page", "toc_titlepage")]
    if len(items) > _TOC_GROUP_THRESHOLD:
        for start in range(0, len(items), _TOC_GROUP_SIZE):
            group = items[start : start + _TOC_GROUP_SIZE]
            first, last = ordered[start].number, ordered[start + len(group) - 1].number
            toc.append((epub.Section(f"Chapters {first}–{last}", href=group[0].file_name), tuple(group)))
    else:
        toc.extend(items)
    book.toc = toc

    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = (["cover"] if has_cover else []) + [title_page, "nav", *items]

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_name(output_path.name + ".tmp")
    epub.write_epub(str(tmp_path), book, {})
    os.replace(tmp_path, output_path)
    return output_path
