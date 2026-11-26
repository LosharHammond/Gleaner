"""Wikipedia, Internet Archive, Commons and podcast search parsers against canned API responses."""

import asyncio
import json

import httpx
import pytest

from gleaner.modes import media, podcast, wiki


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def mock_http(monkeypatch):
    routes = {}

    def handler(request: httpx.Request) -> httpx.Response:
        for key, payload in routes.items():
            if key in str(request.url):
                return httpx.Response(200, json=payload)
        return httpx.Response(404, json={})

    real = httpx.AsyncClient

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    return routes


def test_parse_wiki_url():
    assert wiki.parse_wiki_url("https://en.m.wikipedia.org/wiki/Gleaning_%28farming%29") == ("en", "Gleaning (farming)")
    assert wiki.parse_wiki_url("https://fr.wikipedia.org/w/index.php?title=Glanage") == ("fr", "Glanage")
    with pytest.raises(ValueError):
        wiki.parse_wiki_url("https://example.com/wiki/X")


def test_wiki_article_and_links(mock_http):
    html = ('<div class="mw-parser-output"><p>Gleaning links to <a href="/wiki/Harvest">Harvest</a>, '
            '<a href="/wiki/File:X.jpg">a file</a> and <a href="/wiki/Ruth_(biblical_figure)">Ruth</a>.'
            '<sup class="reference">[1]</sup></p><span class="mw-editsection">edit</span>'
            '<table class="navbox"><tr><td><a href="/wiki/Nav">Nav</a></td></tr></table></div>')
    mock_http["api.php"] = {"parse": {"title": "Gleaning", "displaytitle": "<i>Gleaning</i>", "text": html}}

    class Ctx:
        _c = None
        async def http(self):
            self._c = self._c or httpx.AsyncClient()
            return self._c

    article = run(wiki.fetch_article(Ctx(), "en", "Gleaning"))
    assert article["title"] == "Gleaning"
    assert "[1]" not in article["html"] and "edit" not in article["html"] and "Nav" not in article["html"]
    assert wiki.article_links(article["raw_html"], 10) == ["Harvest", "Ruth (biblical figure)"]


def test_internet_archive_search_and_files(mock_http):
    mock_http["advancedsearch.php"] = {"response": {"docs": [
        {"identifier": "night_of_the_living_dead", "title": "Night of the Living Dead", "mediatype": "movies",
         "creator": ["George A. Romero"], "year": "1968", "licenseurl": "http://creativecommons.org/publicdomain/mark/1.0/"}]}}
    mock_http["/metadata/"] = {"metadata": {"title": "Night", "creator": "Romero", "licenseurl": "http://creativecommons.org/publicdomain/mark/1.0/"},
                               "files": [{"name": "film.mp4", "format": "h.264", "size": "1000", "source": "derivative"},
                                         {"name": "film_meta.xml", "format": "Metadata"},
                                         {"name": "film.ogv", "format": "Ogg Video", "size": "900", "source": "original"},
                                         {"name": "__ia_thumb.jpg", "format": "Item Tile"}]}
    results = run(media.ia_search("living dead", "video"))
    assert results[0]["id"] == "night_of_the_living_dead" and results[0]["creator"] == "George A. Romero"
    md, files = run(media.ia_files("night_of_the_living_dead"))
    assert [f["name"] for f in files] == ["film.ogv", "film.mp4"]   # originals first, metadata/thumbs dropped
    assert "publicdomain" in files[0]["attribution"]


def test_commons_search(mock_http):
    mock_http["commons.wikimedia.org"] = {"query": {"pages": [{"title": "File:Gleaners.jpg", "index": 1, "imageinfo": [{
        "url": "https://upload.wikimedia.org/x/Gleaners.jpg", "size": 2048, "mime": "image/jpeg", "thumburl": "https://t/x.jpg",
        "descriptionurl": "https://commons.wikimedia.org/wiki/File:Gleaners.jpg",
        "extmetadata": {"Artist": {"value": "<a>Millet</a>"}, "LicenseShortName": {"value": "Public domain"}}}]}]}}
    results = run(media.commons_search("gleaners", "image"))
    entry = media.commons_entry(results[0])
    assert results[0]["creator"] == "Millet" and entry["category"] == "image"
    assert "Public domain" in entry["attribution"]


def test_podcast_search(mock_http):
    mock_http["itunes.apple.com"] = {"results": [{"collectionName": "Quiet", "artistName": "Host", "feedUrl": "https://f/feed.xml"},
                                                 {"collectionName": "No feed"}]}
    results = run(podcast.search_podcasts("quiet"))
    assert len(results) == 1 and results[0]["feed_url"] == "https://f/feed.xml"
