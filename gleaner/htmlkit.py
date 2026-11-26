"""Turn arbitrary web HTML into a small, safe, XHTML-valid subset (for EPUB/reader) and plain text."""

from __future__ import annotations

import html
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from .epub_builder import clean_xml_text

BLOCK_TAGS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "blockquote", "pre", "hr", "table",
              "thead", "tbody", "tr", "th", "td", "figure", "figcaption", "dl", "dt", "dd"}
INLINE_TAGS = {"em", "strong", "i", "b", "u", "s", "sub", "sup", "code", "a", "br", "small", "mark", "q", "cite", "abbr"}
DROP_TAGS = {"script", "style", "noscript", "svg", "iframe", "object", "embed", "form", "input", "button", "select",
             "textarea", "nav", "footer", "header", "aside", "template", "canvas", "video", "audio", "picture", "img",
             "source", "link", "meta"}
# Containers we unwrap (keep children).
UNWRAP_TAGS = {"div", "section", "article", "main", "span", "font", "center", "body", "html", "details", "summary"}
HEADING_MAP = {"h1": "h2", "h2": "h2", "h3": "h3", "h4": "h4", "h5": "h4", "h6": "h4"}
WIKI_JUNK = (".mw-editsection, .reference, .noprint, .navbox, .vertical-navbox, .metadata, .mw-empty-elt, "
             "sup.reference, .reflist, .hatnote, .ambox, .shortdescription, .mw-jump-link, .catlinks, style")


def _render(node: Tag | NavigableString, base_url: str) -> str:
    if isinstance(node, Comment):
        return ""
    if isinstance(node, NavigableString):
        return clean_xml_text(str(node))
    name = node.name.lower() if node.name else ""
    if name in DROP_TAGS:
        return ""
    inner = "".join(_render(child, base_url) for child in node.children)
    if name in UNWRAP_TAGS or not name:
        return inner
    if name == "br":
        return "<br/>"
    if name == "hr":
        return "<hr/>"
    if name in HEADING_MAP:
        tag = HEADING_MAP[name]
        return f"<{tag}>{inner}</{tag}>" if inner.strip() else ""
    if name == "a":
        href = node.get("href") or ""
        if href.startswith(("http://", "https://", "/")) or (href and not href.startswith(("#", "javascript:", "mailto:"))):
            absolute = urljoin(base_url, href) if base_url else href
            if absolute.startswith(("http://", "https://")):
                return f'<a href="{html.escape(absolute, quote=True)}">{inner}</a>'
        return inner
    if name in BLOCK_TAGS or name in INLINE_TAGS:
        if name in ("table", "thead", "tbody", "tr", "th", "td") and not inner.strip():
            return ""
        if name in ("p", "li", "blockquote", "figcaption", "dd", "dt", "pre") and not re.sub(r"<br/>", "", inner).strip():
            return ""
        return f"<{name}>{inner}</{name}>"
    return inner


def sanitize_html(fragment: str, base_url: str = "", wiki: bool = False) -> str:
    """Return a safe XHTML fragment containing only simple text-formatting tags."""
    soup = BeautifulSoup(fragment or "", "lxml")
    if wiki:
        for junk in soup.select(WIKI_JUNK):
            junk.decompose()
    root = soup.body or soup
    out = "".join(_render(child, base_url) for child in root.children)
    # Wrap stray top-level text in paragraphs.
    out = re.sub(r"\n{2,}", "\n", out).strip()
    if out and not out.startswith("<"):
        out = f"<p>{out}</p>"
    return out


def html_to_paragraphs(fragment: str) -> list[str]:
    """Plain-text paragraphs (one per block element) for Markdown, TXT, TTS and search."""
    soup = BeautifulSoup(fragment or "", "lxml")
    for bad in soup.find_all(list(DROP_TAGS)):
        bad.decompose()
    blocks: list[str] = []
    for el in soup.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote", "pre", "figcaption", "dt", "dd", "td"]):
        if el.find_parent(["p", "li", "blockquote", "pre", "td"]) is not None and el.name not in ("li",):
            continue
        text = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
        if not text:
            continue
        if el.name in ("h1", "h2", "h3", "h4", "h5", "h6"):
            text = "## " + text if el.name in ("h1", "h2") else "### " + text
        elif el.name == "li":
            text = "• " + text
        blocks.append(text)
    if not blocks:
        text = soup.get_text("\n")
        blocks = [re.sub(r"\s+", " ", line).strip() for line in text.split("\n") if line.strip()]
    return blocks


def paragraphs_to_html(paragraphs: list[str]) -> str:
    parts = []
    for p in paragraphs:
        if p.startswith("### "):
            parts.append(f"<h3>{clean_xml_text(p[4:])}</h3>")
        elif p.startswith("## "):
            parts.append(f"<h2>{clean_xml_text(p[3:])}</h2>")
        else:
            parts.append(f"<p>{clean_xml_text(p)}</p>")
    return "\n".join(parts)
