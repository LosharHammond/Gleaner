"""Create: country signals, topic evidence, angles and production briefs (canned API responses, no network)."""

import asyncio
import json
import zipfile

import httpx
import pytest
from lxml import etree

from gleaner import ideas
from gleaner.exports import export_item
from gleaner.library import Library


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def mock_http(monkeypatch):
    routes, calls = {}, []

    def handler(request):
        calls.append(request)
        for key, payload in routes.items():
            if key in str(request.url):
                return httpx.Response(200, json=payload)
        return httpx.Response(404, json={})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **kw: real(*a, **{**kw, "transport": httpx.MockTransport(handler)}))
    routes["__calls__"] = calls
    return routes


def test_country_signals(mock_http):
    mock_http["top-per-country/GH"] = {"items": [{"articles": [
        {"article": "Main_Page", "project": "en.wikipedia", "views_ceil": 9000, "rank": 1},
        {"article": "Black_Stars", "project": "en.wikipedia", "views_ceil": 1200, "rank": 2},
        {"article": "Q42", "project": "wikidata", "views_ceil": 900, "rank": 3}]}]}
    mock_http["podcasts/top/15"] = {"feed": {"results": [{"name": "Ghana Talks", "url": "https://podcasts.apple.com/x", "genres": [{"name": "News"}]}]}}
    mock_http["youtube/v3/videos"] = {"items": [{"id": "abc", "snippet": {"title": "Match highlights", "publishedAt": "2026-11-25T10:00:00Z", "channelTitle": "Sports"},
                                                 "statistics": {"viewCount": "54321"}}]}
    sig = run(ideas.country_signals("gh", {"youtube_api_key": "K"}))
    by = {s["id"]: s for s in sig["sections"]}
    assert [e["title"] for e in by["wikipedia"]["items"]] == ["Black Stars"]          # main page & wikidata dropped
    assert by["youtube"]["items"][0]["metric"] == 54321
    assert by["podcasts"]["items"][0]["detail"] == "News"
    no_key = run(ideas.country_signals("gh", {}))
    assert "API key" in {s["id"]: s for s in no_key["sections"]}["youtube"]["error"]


def test_topic_evidence_and_angles(mock_http):
    mock_http["rest.php/v1/search/page"] = {"pages": [{"key": "Jollof_rice", "title": "Jollof rice", "description": "West African dish"}]}
    mock_http["per-article/en.wikipedia"] = {"items": [{"timestamp": f"202611{d:02d}00", "views": 100 if d <= 18 else 160} for d in range(1, 26)]}
    mock_http["gdeltproject"] = {"articles": [{"title": "Jollof wars heat up", "url": "https://n/1", "domain": "n", "seendate": "20261120T100000Z"}]}
    mock_http["itunes.apple.com/search"] = {"results": [{"trackName": "Ep 4: Jollof", "trackViewUrl": "https://p/4", "releaseDate": "2026-11-01T00:00:00Z", "collectionName": "Food Pod"}]}
    r = run(ideas.topic_evidence("jollof rice", "GH", "Ghana", "en", {}))
    assert r["momentum"]["change"] == 60 and len(r["momentum"]["series"]) == 25
    gdelt_call = [c for c in mock_http["__calls__"] if "gdelt" in str(c.url)][0]
    assert "sourcecountry:ghana" in str(gdelt_call.url.params["query"])
    ids = [a["id"] for a in r["angles"]]
    assert ids[:2] == ["explainer", "news"] and "60%" in r["angles"][0]["why"]


@pytest.mark.parametrize("production,needle", [("ai", "AI video prompt"), ("phone", "Handheld"), ("voiceover", "stock"), ("talking", "eye level")])
def test_template_brief_modes(production, needle):
    b = ideas.template_brief({"topic": "jollof rice", "angle": "Who makes the best jollof?", "platform": "tiktok", "production": production,
                              "audience": "students", "country_name": "Ghana", "evidence": [{"title": "Jollof wars", "url": "https://n/1", "date": "2026-11-20", "source": "news"}]})
    assert b["platform"] == "TikTok" and len(b["hooks"]) == 3 and b["sources"][0]["url"] == "https://n/1"
    assert any(needle in s["how"] for s in b["shots"])
    long = ideas.template_brief({"topic": "x", "platform": "youtube", "production": production})
    assert long["outline"][0]["time"].startswith("0:00")


def test_ai_brief_anthropic_and_fallback(mock_http):
    reply = {"title": "Best jollof", "hooks": ["a", "b", "c"], "outline": [{"time": "0-2s", "beat": "Hook", "content": "a"}], "script": ["Line"],
             "shots": [{"shot": "1", "what": "x", "how": "y"}], "on_screen_text": ["t"], "caption": "c", "hashtags": ["#j"],
             "production_notes": "n", "facts_to_check": ["Jollof wars (news)"]}
    mock_http["api.anthropic.com/v1/messages"] = {"content": [{"type": "text", "text": "Here you go:\n" + json.dumps(reply)}]}
    b = run(ideas.make_brief({"topic": "jollof", "angle": "Best", "platform": "reels"}, {"llm_provider": "anthropic", "llm_api_key": "k"}))
    assert b["title"] == "Best jollof" and b["generated_by"].startswith("anthropic") and b["checklist"][0].startswith("Check: Jollof")
    sent = [c for c in mock_http["__calls__"] if "anthropic" in str(c.url)][0]
    assert sent.headers["x-api-key"] == "k" and json.loads(sent.content)["model"] == "claude-sonnet-5-5"
    b2 = run(ideas.make_brief({"topic": "jollof", "platform": "x"}, {"llm_provider": "openai", "llm_base_url": "http://localhost:11434/v1"}))
    assert b2["generated_by"] == "templates" and "didn't answer" in b2["warning"]          # endpoint 404 → templates


def test_brief_saved_and_exported(tmp_path):
    lib = Library(tmp_path)
    b = ideas.template_brief({"topic": "jollof", "angle": "Jollof & you <3", "platform": "tiktok", "production": "ai",
                              "evidence": [{"title": "A \"quoted\" title", "url": "https://n/1?a=1&b=2", "date": "2026-11-20", "source": "news"}]})
    html, paras = ideas.brief_html(b)
    item = lib.new_item("brief", b["title"], "gleaner:brief")
    lib.write_chapter(item.id, 1, {"title": b["title"], "html": html, "paragraphs": paras})
    with zipfile.ZipFile(export_item(lib, item.id, "epub")) as z:
        for name in z.namelist():
            if name.endswith(".xhtml"):
                etree.fromstring(z.read(name))
    assert "## Hook options" in export_item(lib, item.id, "md").read_text(encoding="utf-8")
