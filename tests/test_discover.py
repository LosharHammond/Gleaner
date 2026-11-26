"""Discover sources and link embeds, against canned API responses (no network)."""

import asyncio

import httpx
import pytest

from gleaner import discover


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def mock_http(monkeypatch):
    routes = {}
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        for key, (status, payload) in routes.items():
            if key in str(request.url):
                return httpx.Response(status, json=payload) if not isinstance(payload, str) else httpx.Response(status, text=payload)
        return httpx.Response(404, json={})

    real = httpx.AsyncClient

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    routes["__seen__"] = (0, seen)
    return routes


def test_youtube_needs_key_then_uses_official_embed(mock_http):
    with pytest.raises(discover.NeedsKey):
        run(discover.youtube("cats", {}))
    mock_http["googleapis.com/youtube/v3/search"] = (200, {"items": [
        {"id": {"videoId": "abcdefghijk"}, "snippet": {"title": "Cats &amp; dogs", "channelTitle": "Pets", "publishedAt": "2026-01-02T00:00:00Z",
                                                       "thumbnails": {"medium": {"url": "https://i.ytimg.com/x.jpg"}}}}]})
    r = run(discover.youtube("cats", {"youtube_api_key": "KEY"}))[0]
    assert r["title"] == "Cats & dogs" and r["play"]["src"].startswith("https://www.youtube-nocookie.com/embed/abcdefghijk")
    assert r["save"] == {"action": "link"}            # never a download


def test_peertube_and_download_permission(mock_http):
    mock_http["sepiasearch.org"] = (200, {"data": [{"name": "Talk", "uuid": "u1", "embedPath": "/videos/embed/u1", "duration": 125,
                                                     "account": {"host": "tube.example"}, "channel": {"displayName": "Chan"},
                                                     "url": "https://tube.example/w/u1", "licence": {"label": "Attribution"}}]})
    r = run(discover.peertube("talk", {}))[0]
    assert r["play"]["src"].startswith("https://tube.example/videos/embed/u1") and r["duration"] == "2:05"
    mock_http["tube.example/api/v1/videos/u1"] = (200, {"name": "Talk", "downloadEnabled": False})
    assert run(discover.peertube_download("tube.example", "u1")) is None
    mock_http["tube.example/api/v1/videos/u1"] = (200, {"name": "Talk", "downloadEnabled": True, "files": [
        {"resolution": {"id": 1080}, "fileDownloadUrl": "https://tube.example/d/1080.mp4"},
        {"resolution": {"id": 720}, "fileDownloadUrl": "https://tube.example/d/720.mp4"}]})
    assert run(discover.peertube_download("tube.example", "u1"))["url"].endswith("720.mp4")


def test_radio_openverse_wikipedia_gutenberg_news(mock_http):
    mock_http["radio-browser.info"] = (200, [{"name": " Jazz FM ", "url_resolved": "https://s.example/jazz", "country": "UK", "tags": "jazz,smooth"},
                                             {"name": "Insecure", "url_resolved": "http://s.example/x"}])
    radio = run(discover.radio("jazz", {}))
    assert [r["title"] for r in radio] == ["Jazz FM"] and radio[0]["play"]["live"]
    mock_http["api.openverse.org/v1/audio"] = (200, {"results": [{"title": "Song", "creator": "Me", "url": "https://cdn/x.mp3", "license": "by",
                                                                   "license_version": "4.0", "duration": 61000, "foreign_landing_url": "https://jamendo/x"}]})
    a = run(discover.openverse_audio("song", {}))[0]
    assert a["license"] == "CC BY 4.0" and a["duration"] == "1:01" and "Creator: Me" in a["save"]["attribution"]
    mock_http["wikipedia.org/w/rest.php"] = (200, {"pages": [{"key": "Gleaning", "title": "Gleaning", "description": "Farming practice",
                                                              "thumbnail": {"url": "//upload/x.jpg"}}]})
    w = run(discover.wikipedia("gleaning", {}))[0]
    assert w["thumb"] == "https://upload/x.jpg" and w["play"]["read"] == {"type": "wiki", "lang": "en", "title": "Gleaning"}
    mock_http["gutendex.com/books"] = (200, {"results": [{"id": 84, "title": "Frankenstein", "authors": [{"name": "Shelley, Mary"}],
                                                          "formats": {"application/epub+zip": "https://g/84.epub", "image/jpeg": "https://g/84.jpg"}, "download_count": 5}]})
    g = run(discover.gutenberg("frankenstein", {}))[0]
    assert g["save"]["url"] == "https://g/84.epub" and g["creator"] == "Shelley, Mary"
    mock_http["api.gdeltproject.org"] = (200, {"articles": [{"title": "Big news", "url": "https://n/1", "domain": "n", "seendate": "20261120T101010Z"},
                                                            {"title": "big news", "url": "https://m/1", "domain": "m"}]})
    n = run(discover.news("news", {}))
    assert len(n) == 1 and n[0]["date"] == "2026-11-20" and n[0]["play"]["read"]["type"] == "web"


@pytest.mark.parametrize("url,provider,src_part,ratio", [
    ("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=1", "YouTube", "embed/dQw4w9WgXcQ", "16/9"),
    ("https://youtube.com/shorts/abcdefghijk", "YouTube", "embed/abcdefghijk", "9/16"),
    ("https://www.tiktok.com/@scout2015/video/6718335390845095173", "TikTok", "player/v1/6718335390845095173", "9/16"),
    ("https://vimeo.com/76979871", "Vimeo", "player.vimeo.com/video/76979871", "16/9"),
    ("https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC", "Spotify", "embed/track/4uLU6hMCjMI75M1A2tKUQC", "audio"),
    ("https://www.instagram.com/reel/Cabc123/", "Instagram", "instagram.com/reel/Cabc123/embed", "4/5"),
    ("https://x.com/user/status/12345", "X", "Tweet.html?id=12345", "4/5"),
])
def test_embeds(mock_http, url, provider, src_part, ratio):
    card = run(discover.embed_for(url))
    assert card["provider"] == provider and src_part in card["play"]["src"] and card["play"]["ratio"] == ratio
    assert card["save"] == {"action": "link"}


def test_unknown_link_has_no_embed(mock_http):
    assert run(discover.embed_for("https://example.com/page")) is None
