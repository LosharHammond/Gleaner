"""Build EPUB / Markdown / TXT / JSON / print-ready HTML / ZIP from library items."""

from __future__ import annotations

import html
import json
import re
import zipfile
from pathlib import Path
from typing import Any

from .epub_builder import EpubChapter, EpubMetadata, build_epub, clean_xml_text, display_title
from .library import TEXT_KINDS, Item, Library

FORMATS = ("epub", "md", "txt", "json", "html", "zip")
KIND_LABEL = {"book": "Book", "articles": "Articles", "wiki": "Wikipedia", "mirror": "Website", "brief": "Production brief"}


def _replacer(item: Item):
    rules = [(r.get("find", ""), r.get("replace", "")) for r in item.data.get("replacements", []) if r.get("find")]
    if not rules:
        return lambda text: text
    pattern = re.compile("|".join(re.escape(f) for f, _ in sorted(rules, key=lambda r: -len(r[0]))))
    table = dict(rules)
    return lambda text: pattern.sub(lambda m: table[m.group(0)], text)


def apply_replacements(item: Item, chapter: dict[str, Any]) -> dict[str, Any]:
    fix = _replacer(item)
    out = dict(chapter)
    out["title"] = fix(chapter.get("title") or "")
    out["paragraphs"] = [fix(p) for p in chapter.get("paragraphs", [])]
    if chapter.get("html"):
        # only touch text between tags
        out["html"] = re.sub(r">([^<]+)<", lambda m: ">" + fix(m.group(1)) + "<", chapter["html"])
    return out


def chapter_heading(item: Item, chapter: dict[str, Any]) -> str:
    number = int(chapter.get("chapter_number", 0))
    if item.kind == "book":
        return display_title(number, chapter.get("title"))
    return chapter.get("title") or f"Part {number}"


def exports_dir(library: Library, item: Item) -> Path:
    folder = library.item_dir(item.id) / "exports"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def export_item(library: Library, item_id: str, fmt: str) -> Path:
    if fmt not in FORMATS:
        raise ValueError(f"Unknown format {fmt!r}")
    item = library.get(item_id)
    base = re.sub(r"[^A-Za-z0-9]+", "-", item.title).strip("-")[:80] or item.id
    out = exports_dir(library, item) / f"{base}.{fmt}"
    if fmt == "zip":
        return _zip(library, item, out)
    if item.kind not in TEXT_KINDS:
        raise ValueError("This item holds files; use “zip” to export it.")
    chapters = [apply_replacements(item, c) for c in library.iter_chapters(item.id)]
    if not chapters:
        raise ValueError("Nothing has been downloaded yet.")
    source_note = _source_note(item)

    if fmt == "epub":
        cover_path = library.item_dir(item.id) / item.cover_file if item.cover_file else None
        meta = EpubMetadata(title=item.title, author=item.author or item.site or "Unknown",
                            language=item.data.get("language", "en"),
                            description=(item.description + ("\n\n" + source_note if source_note else "")).strip(),
                            source_url=item.source_url, tags=[KIND_LABEL.get(item.kind, item.kind)])
        epub_chapters = []
        for index, c in enumerate(chapters, start=1):
            body = c.get("html")
            if body and c.get("url") and item.kind != "book":
                body += f'<p class="book-source">Source: <a href="{html.escape(c["url"], quote=True)}">{clean_xml_text(c["url"])}</a></p>'
            if item.kind == "book":
                epub_chapters.append(EpubChapter(int(c["chapter_number"]), c.get("title") or "", c.get("paragraphs", []), body))
            else:
                epub_chapters.append(EpubChapter(index, c.get("title") or f"Part {index}", c.get("paragraphs", []), body,
                                                 plain_title=True))
        return build_epub(meta, epub_chapters, out,
                          cover=cover_path.read_bytes() if cover_path and cover_path.exists() else None)

    if fmt == "json":
        payload = {"item": {k: v for k, v in item.to_json().items() if k != "data"}, "chapters": chapters}
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return out

    if fmt in ("md", "txt"):
        lines = [f"# {item.title}" if fmt == "md" else item.title, ""]
        if item.author:
            lines += [f"*{item.author}*" if fmt == "md" else item.author, ""]
        if item.source_url:
            lines += [f"Source: {item.source_url}", ""]
        if source_note:
            lines += [source_note, ""]
        for c in chapters:
            heading = chapter_heading(item, c)
            lines += ["", f"## {heading}" if fmt == "md" else heading.upper(), ""]
            for p in c.get("paragraphs", []):
                if fmt == "txt":
                    p = re.sub(r"^#+\s*", "", p)
                lines += [p, ""]
        out.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
        return out

    # print-ready HTML (open it and use "Print → Save as PDF")
    toc = "\n".join(f'<li><a href="#c{i}">{html.escape(chapter_heading(item, c))}</a></li>' for i, c in enumerate(chapters))
    body = []
    for i, c in enumerate(chapters):
        inner = c.get("html") or "".join(f"<p>{html.escape(p)}</p>" for p in c.get("paragraphs", []))
        body.append(f'<section id="c{i}"><h2>{html.escape(chapter_heading(item, c))}</h2>{inner}</section>')
    page = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{html.escape(item.title)}</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body{{font:18px/1.65 Charter,"Iowan Old Style","Palatino Linotype",Georgia,serif;color:#1d2230;max-width:36em;margin:3em auto;padding:0 1.2em}}
h1{{font-size:2.2em;line-height:1.15;margin:0 0 .2em}} h2{{font-size:1.35em;margin-top:2.4em}}
.meta{{color:#5b6275;margin-bottom:2.5em}} a{{color:#2f4fa8}} nav ol{{padding-left:1.2em}}
section{{break-before:page}} blockquote{{margin:1em 0;padding-left:1em;border-left:3px solid #d9b44a;color:#41485a}}
pre{{white-space:pre-wrap}} table{{border-collapse:collapse}} td,th{{border:1px solid #ccd;padding:.2em .5em}}
@media print{{body{{margin:0;max-width:none;font-size:12pt}} nav{{break-after:page}} a{{color:inherit;text-decoration:none}}}}
</style></head><body>
<h1>{html.escape(item.title)}</h1>
<p class="meta">{html.escape(item.author or item.site)}{"<br>" + html.escape(source_note) if source_note else ""}<br><a href="{html.escape(item.source_url, quote=True)}">{html.escape(item.source_url)}</a></p>
<nav><h2>Contents</h2><ol>{toc}</ol></nav>
{''.join(body)}
</body></html>"""
    out.write_text(page, encoding="utf-8")
    return out


def _source_note(item: Item) -> str:
    if item.kind == "wiki":
        return "Text from Wikipedia, available under the Creative Commons Attribution-ShareAlike 4.0 License."
    return ""


def _zip(library: Library, item: Item, out: Path) -> Path:
    root = library.item_dir(item.id)
    tmp = out.with_name(out.name + ".tmp")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(root.rglob("*")):
            if path.is_file() and "exports" not in path.relative_to(root).parts and not path.name.endswith(".tmp"):
                archive.write(path, path.relative_to(root).as_posix())
    tmp.replace(out)
    return out
