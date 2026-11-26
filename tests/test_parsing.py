"""Pure parsing helpers: feeds, chapter detection, next links, HTML cleaning, titles."""

from gleaner.core import clean_title
from gleaner.feeds import looks_like_feed, parse_feed
from gleaner.htmlkit import html_to_paragraphs, sanitize_html
from gleaner.modes.book import detect_chapter_list, order_chapters
from gleaner.pagekit import find_next_link, looks_blocked

RSS = """<?xml version="1.0"?><rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"
xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><title>Pod</title><itunes:image href="http://x/c.jpg"/>
<item><title>One</title><guid>g1</guid><pubDate>Mon, 10 Nov 2026 10:00:00 GMT</pubDate>
<enclosure url="http://x/1.mp3" type="audio/mpeg" length="123"/><content:encoded><![CDATA[<p>Hi</p>]]></content:encoded></item>
<item><title>Two</title><guid>g2</guid><enclosure url="http://x/2.mp3" type="audio/mpeg" length="5"/></item>
</channel></rss>"""
ATOM = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>Blog</title>
<link rel="self" href="http://b/feed"/><link rel="alternate" href="http://b/"/>
<entry><title>Post</title><id>p1</id><link rel="alternate" href="http://b/p1"/><updated>2026-11-01T10:00:00Z</updated>
<content type="html">&lt;p&gt;Body&lt;/p&gt;</content></entry></feed>"""


def test_rss_podcast():
    assert looks_like_feed(RSS)
    feed = parse_feed(RSS)
    assert feed.title == "Pod" and feed.image == "http://x/c.jpg"
    assert feed.is_podcast
    assert [e.guid for e in feed.entries] == ["g1", "g2"]
    assert feed.entries[0].enclosure_length == 123 and feed.entries[0].timestamp > 0
    assert "Hi" in feed.entries[0].content_html


def test_atom_prefers_alternate_link():
    feed = parse_feed(ATOM)
    assert feed.link == "http://b/"          # not the rel=self link
    assert feed.entries[0].link == "http://b/p1"
    assert not feed.is_podcast


def _links(pairs, chrome=False):
    return [{"href": h, "text": t, "rel": "", "cls": "", "chrome": chrome} for h, t in pairs]


def test_chapter_list_sorted_by_number_even_if_newest_first():
    links = _links([(f"https://n.example/b/chapter-{n}", f"Chapter {n}") for n in range(10, 0, -1)])
    links += _links([("https://n.example/tag/1", "Tag 1"), ("https://n.example/tag/2", "Tag 2")])
    found = detect_chapter_list(links, "https://n.example/b")
    assert [h.rsplit("-", 1)[1] for h, _ in found] == [str(n) for n in range(1, 11)]


def test_chapter_list_ignores_header_links_and_other_sites():
    links = _links([(f"https://other.example/c/chapter-{n}", f"Chapter {n}") for n in range(1, 6)])
    links += _links([(f"https://n.example/c/chapter-{n}", f"Chapter {n}") for n in range(1, 6)], chrome=True)
    assert detect_chapter_list(links, "https://n.example/c") == []


def test_order_reverses_descending_when_numbers_are_ambiguous():
    entries = [("https://n.example/s/9", "Finale"), ("https://n.example/s/5", "Middle"), ("https://n.example/s/1", "Start")]
    assert [t for _, t in order_chapters(entries)] == ["Start", "Middle", "Finale"]


def test_find_next_link():
    links = [{"href": "https://s.example/ep/3", "text": "Prev", "rel": "", "cls": "", "chrome": False},
             {"href": "https://s.example/ep/5", "text": "Next ›", "rel": "", "cls": "", "chrome": False},
             {"href": "https://elsewhere.example/ep/5", "text": "Next", "rel": "next", "cls": "", "chrome": False}]
    assert find_next_link(links, "https://s.example/ep/4") == "https://s.example/ep/5"


def test_sanitize_keeps_structure_and_drops_scripts():
    out = sanitize_html('<div><h1>T</h1><p onclick="x()">a <b>b</b> <a href="/z">z</a><script>bad()</script></p><img src=x></div>',
                        "https://e.example/a/")
    assert out == '<h2>T</h2><p>a <b>b</b> <a href="https://e.example/z">z</a></p>'
    assert html_to_paragraphs(out) == ["## T", "a b z"]


def test_security_check_text_is_not_content():
    assert looks_blocked(["Security Check Required", "We've detected unusual reading activity from your IP address."])
    assert not looks_blocked(["An ordinary paragraph about verifying facts."] * 3)


def test_clean_title():
    assert clean_title("Big story | The Daily") == "Big story"
    assert clean_title("Global Test - WTR-LAB") == "Global Test"
    assert clean_title("Read Something Online") == "Something"
