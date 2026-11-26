"""Create: research what an audience is interested in, inspect the evidence, and write a production brief.

Signals come only from official, public sources:
  * Wikipedia — most-read articles per country (Wikimedia Analytics API) and an article's daily views
  * YouTube Data API — most popular videos per country and recent top videos for a topic (free key)
  * Apple Podcasts — top shows per country; podcast search per country
  * GDELT — news coverage of a topic, filtered to a country's press

Every piece of evidence keeps its date and source link. Briefs are written by built-in templates, or by an
AI model if the user adds a key (Anthropic, or any OpenAI-compatible endpoint such as OpenAI or a local Ollama).
"""

from __future__ import annotations

import asyncio
import datetime as dt
from html import escape
import json
import re
from typing import Any
from urllib.parse import quote

import httpx

from .jobs import USER_AGENT

WIKI_SKIP = re.compile(r"^(Main_Page|Special:|Wikipedia:|Portal:|Help:|File:|Template:|Category:|Talk:|User:|"
                       r"Hauptseite|Accueil|Página_principal|Pagina_principale|-$|Xxx|XXX)", re.I)
WIKI_SKIP_PROJECTS = re.compile(r"commons|wikidata|meta|species|mediawiki", re.I)

PLATFORMS: dict[str, dict[str, Any]] = {
    "tiktok": {"label": "TikTok", "ratio": "9:16 vertical", "length": "30–60 seconds", "seconds": 45,
               "notes": "Hook in the first 1–2 seconds; on-screen text throughout; trending sound optional (check it's licensed for your use)."},
    "shorts": {"label": "YouTube Shorts", "ratio": "9:16 vertical", "length": "30–60 seconds", "seconds": 50,
               "notes": "Loopable ending; title doubles as the hook; pin a comment linking to a longer video."},
    "reels": {"label": "Instagram Reels", "ratio": "9:16 vertical", "length": "15–45 seconds", "seconds": 30,
              "notes": "Strong cover frame; captions burned in; share-worthy payoff at the end."},
    "youtube": {"label": "YouTube video", "ratio": "16:9 horizontal", "length": "8–12 minutes", "seconds": 600,
                "notes": "Promise the payoff in the first 30 seconds; chapters in the description; custom thumbnail with 3–4 words."},
    "x": {"label": "X (Twitter) video", "ratio": "16:9 or 1:1", "length": "30–90 seconds", "seconds": 60,
          "notes": "Works muted — captions essential; post with a one-line take and a source link."},
    "podcast": {"label": "Podcast episode", "ratio": "audio (optional video 16:9)", "length": "15–30 minutes", "seconds": 1200,
                "notes": "Cold open with the most surprising fact; segment headings; show notes with every source."},
}
PRODUCTIONS: dict[str, str] = {
    "phone": "Filming on a phone",
    "ai": "AI-generated video",
    "voiceover": "Voice-over with visuals (stock, screen recordings, slides)",
    "talking": "Talking to camera",
}


def _client(timeout: float = 20) -> httpx.AsyncClient:
    return httpx.AsyncClient(headers={"User-Agent": USER_AGENT}, timeout=timeout, follow_redirects=True)


def _ev(source: str, title: str, url: str, date: str = "", metric: int | None = None, metric_label: str = "",
        thumb: str | None = None, detail: str = "") -> dict[str, Any]:
    return {"source": source, "title": title, "url": url, "date": date, "metric": metric, "metric_label": metric_label,
            "thumb": thumb, "detail": detail}


# --------------------------------------------------------------------------------------- country signals


async def wiki_top_in_country(country: str, limit: int = 20) -> list[dict[str, Any]]:
    """Most-read Wikipedia articles in a country (the API lags a day or two, so try recent days)."""
    async with _client() as c:
        for back in range(1, 5):
            day = dt.date.today() - dt.timedelta(days=back)
            r = await c.get(f"https://wikimedia.org/api/rest_v1/metrics/pageviews/top-per-country/{country.upper()}/all-access/"
                            f"{day:%Y}/{day:%m}/{day:%d}")
            if r.status_code == 200:
                articles = (r.json().get("items") or [{}])[0].get("articles", [])
                out = []
                for a in articles:
                    name, project = a.get("article", ""), a.get("project", "")
                    if WIKI_SKIP.match(name) or WIKI_SKIP_PROJECTS.search(project) or "wikipedia" not in project:
                        continue
                    host = project if project.endswith(".org") else f"{project}.org"
                    out.append(_ev("wikipedia", name.replace("_", " "), f"https://{host}/wiki/{quote(name)}", day.isoformat(),
                                   a.get("views_ceil") or a.get("views"), "views that day", detail=project))
                    if len(out) >= limit:
                        break
                return out
    return []


async def youtube_popular(country: str, key: str, limit: int = 15) -> list[dict[str, Any]]:
    async with _client() as c:
        r = await c.get("https://www.googleapis.com/youtube/v3/videos", params={
            "part": "snippet,statistics", "chart": "mostPopular", "regionCode": country.upper(), "maxResults": str(limit), "key": key})
        r.raise_for_status()
        items = r.json().get("items", [])
    return [_ev("youtube", v["snippet"]["title"], f"https://www.youtube.com/watch?v={v['id']}", v["snippet"].get("publishedAt", "")[:10],
                int(v.get("statistics", {}).get("viewCount", 0) or 0), "views", (v["snippet"].get("thumbnails", {}).get("medium") or {}).get("url"),
                v["snippet"].get("channelTitle", "")) for v in items]


async def podcast_chart(country: str, limit: int = 15) -> list[dict[str, Any]]:
    async with _client() as c:
        r = await c.get(f"https://rss.marketingtools.apple.com/api/v2/{country.lower()}/podcasts/top/{limit}/podcasts.json")
        if r.status_code >= 400:
            r = await c.get(f"https://rss.applemarketingtools.com/api/v2/{country.lower()}/podcasts/top/{limit}/podcasts.json")
        r.raise_for_status()
        results = r.json().get("feed", {}).get("results", [])
    return [_ev("podcasts", p.get("name", ""), p.get("url", ""), "", i + 1, "chart position", p.get("artworkUrl100"),
                ", ".join(g.get("name", "") for g in p.get("genres", []) if g.get("name") != "Podcasts") or p.get("artistName", ""))
            for i, p in enumerate(results)]


async def country_signals(country: str, settings: dict[str, Any]) -> dict[str, Any]:
    key = (settings.get("youtube_api_key") or "").strip()
    tasks: dict[str, Any] = {"wikipedia": wiki_top_in_country(country)}
    if key:
        tasks["youtube"] = youtube_popular(country, key)
    tasks["podcasts"] = podcast_chart(country)
    results = await asyncio.gather(*tasks.values(), return_exceptions=True)
    sections = []
    labels = {"wikipedia": "Most-read on Wikipedia", "youtube": "Most popular on YouTube", "podcasts": "Top podcasts"}
    for name, res in zip(tasks, results):
        sections.append({"id": name, "label": labels[name], "items": [] if isinstance(res, BaseException) else res,
                         "error": f"Couldn't reach this source ({res.__class__.__name__})" if isinstance(res, BaseException) else None})
    if not key:
        sections.insert(1, {"id": "youtube", "label": labels["youtube"], "items": [],
                            "error": "Add a free YouTube API key in Settings to see what's popular on YouTube here."})
    return {"country": country.upper(), "sections": sections, "checked": dt.datetime.now().isoformat(timespec="minutes")}


# --------------------------------------------------------------------------------------- topic evidence


async def wiki_momentum(topic: str, lang: str) -> dict[str, Any] | None:
    """Daily views of the best-matching Wikipedia article over 60 days, and the last-week change."""
    async with _client() as c:
        s = await c.get(f"https://{lang}.wikipedia.org/w/rest.php/v1/search/page", params={"q": topic, "limit": "1"})
        pages = s.json().get("pages", []) if s.status_code == 200 else []
        if not pages:
            return None
        key = pages[0]["key"]
        end = dt.date.today() - dt.timedelta(days=1)
        start = end - dt.timedelta(days=59)
        r = await c.get(f"https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/{lang}.wikipedia/all-access/user/"
                        f"{quote(key, safe='')}/daily/{start:%Y%m%d}/{end:%Y%m%d}")
        if r.status_code != 200:
            return None
        items = r.json().get("items", [])
    series = [{"date": f"{i['timestamp'][:4]}-{i['timestamp'][4:6]}-{i['timestamp'][6:8]}", "views": i["views"]} for i in items]
    last7 = sum(x["views"] for x in series[-7:])
    prev7 = sum(x["views"] for x in series[-14:-7])
    change = round((last7 - prev7) / prev7 * 100) if prev7 else None
    return {"article": pages[0].get("title", key), "url": f"https://{lang}.wikipedia.org/wiki/{quote(key)}",
            "description": pages[0].get("description") or "", "series": series, "last7": last7, "prev7": prev7, "change": change}


async def youtube_topic(topic: str, country: str, lang: str, key: str, limit: int = 12) -> list[dict[str, Any]]:
    after = (dt.datetime.utcnow() - dt.timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    async with _client() as c:
        r = await c.get("https://www.googleapis.com/youtube/v3/search", params={
            "part": "snippet", "q": topic, "type": "video", "order": "viewCount", "publishedAfter": after,
            "regionCode": country.upper(), "relevanceLanguage": lang, "maxResults": str(limit), "safeSearch": "moderate", "key": key})
        r.raise_for_status()
        ids = [i["id"]["videoId"] for i in r.json().get("items", []) if i.get("id", {}).get("videoId")]
        if not ids:
            return []
        v = await c.get("https://www.googleapis.com/youtube/v3/videos", params={"part": "snippet,statistics", "id": ",".join(ids), "key": key})
        v.raise_for_status()
        items = v.json().get("items", [])
    out = [_ev("youtube", x["snippet"]["title"], f"https://www.youtube.com/watch?v={x['id']}", x["snippet"].get("publishedAt", "")[:10],
               int(x.get("statistics", {}).get("viewCount", 0) or 0), "views", (x["snippet"].get("thumbnails", {}).get("medium") or {}).get("url"),
               x["snippet"].get("channelTitle", "")) for x in items]
    return sorted(out, key=lambda e: -(e["metric"] or 0))


async def news_topic(topic: str, country_name: str, limit: int = 15) -> list[dict[str, Any]]:
    query = f'"{topic}"' if " " in topic else topic
    if country_name:
        query += " sourcecountry:" + re.sub(r"[^a-z]", "", country_name.lower())
    async with _client(25) as c:
        r = await c.get("https://api.gdeltproject.org/api/v2/doc/doc", params={
            "query": query, "mode": "ArtList", "format": "json", "maxrecords": "40", "sort": "DateDesc", "timespan": "14d"})
        r.raise_for_status()
        try:
            articles = r.json().get("articles", [])
        except ValueError:
            return []
    seen, out = set(), []
    for a in articles:
        t = (a.get("title") or "").strip()
        if not t or t.lower() in seen:
            continue
        seen.add(t.lower())
        d = a.get("seendate", "")
        out.append(_ev("news", t, a.get("url", ""), f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) >= 8 else "", None, "",
                       a.get("socialimage") or None, a.get("domain", "")))
    return out[:limit]


async def podcasts_topic(topic: str, country: str, limit: int = 8) -> list[dict[str, Any]]:
    async with _client() as c:
        r = await c.get("https://itunes.apple.com/search", params={"media": "podcast", "entity": "podcastEpisode", "term": topic,
                                                                  "country": country.lower(), "limit": str(limit)})
        r.raise_for_status()
        results = r.json().get("results", [])
    return [_ev("podcasts", e.get("trackName", ""), e.get("trackViewUrl", ""), (e.get("releaseDate") or "")[:10], None, "",
                e.get("artworkUrl160") or e.get("artworkUrl60"), e.get("collectionName", "")) for e in results]


async def topic_evidence(topic: str, country: str, country_name: str, lang: str, settings: dict[str, Any]) -> dict[str, Any]:
    key = (settings.get("youtube_api_key") or "").strip()
    jobs: dict[str, Any] = {"momentum": wiki_momentum(topic, lang), "news": news_topic(topic, country_name),
                            "podcasts": podcasts_topic(topic, country)}
    if key:
        jobs["youtube"] = youtube_topic(topic, country, lang, key)
    results = dict(zip(jobs, await asyncio.gather(*jobs.values(), return_exceptions=True)))
    momentum = results.pop("momentum")
    labels = {"youtube": "Top YouTube videos on this, last 30 days", "news": "In the news, last 14 days", "podcasts": "Podcast episodes about it"}
    sections = []
    for name in ("youtube", "news", "podcasts"):
        if name not in results:
            if name == "youtube":
                sections.append({"id": name, "label": labels[name], "items": [], "error": "Add a free YouTube API key in Settings to include YouTube."})
            continue
        res = results[name]
        sections.append({"id": name, "label": labels[name], "items": [] if isinstance(res, BaseException) else res,
                         "error": f"Couldn't reach this source ({res.__class__.__name__})" if isinstance(res, BaseException) else None})
    momentum = None if isinstance(momentum, BaseException) else momentum
    evidence = [e for s in sections for e in s["items"]]
    return {"topic": topic, "country": country.upper(), "momentum": momentum, "sections": sections,
            "angles": suggest_angles(topic, country_name, momentum, evidence),
            "checked": dt.datetime.now().isoformat(timespec="minutes")}


def suggest_angles(topic: str, country_name: str, momentum: dict[str, Any] | None, evidence: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Plain, evidence-linked angle ideas (no AI needed). Each angle says why it's suggested."""
    place = country_name or "your country"
    news = [e for e in evidence if e["source"] == "news"]
    videos = [e for e in evidence if e["source"] == "youtube"]
    pods = [e for e in evidence if e["source"] == "podcasts"]
    angles = []
    rising = momentum and momentum.get("change") is not None and momentum["change"] > 15
    angles.append({"id": "explainer", "title": f"{topic}, explained in plain words",
                   "why": (f"Wikipedia interest is up {momentum['change']}% this week — people are looking it up."
                           if rising else "People search for the basics first; a clear explainer serves newcomers."),
                   "evidence": [momentum["url"]] if momentum else []})
    if news:
        angles.append({"id": "news", "title": f"What “{news[0]['title'][:80]}” means for people in {place}",
                       "why": f"{len(news)} news stories in the last two weeks; the newest is from {news[0]['date'] or 'this week'}.",
                       "evidence": [n["url"] for n in news[:3]]})
    if videos:
        top = videos[0]
        angles.append({"id": "response", "title": f"Your take on what's already working: “{top['title'][:70]}”",
                       "why": f"The top video on this in the last 30 days has {top['metric']:,} views — the audience is there; add your perspective.",
                       "evidence": [v["url"] for v in videos[:3]]})
    angles.append({"id": "local", "title": f"{topic} in {place}: what's different here", "why": "A local angle stands out from global content on the same topic.",
                   "evidence": [n["url"] for n in news[:2]]})
    angles.append({"id": "howto", "title": f"How to get started with {topic} (step by step)", "why": "Practical how-tos are saved and shared more than opinions.", "evidence": []})
    angles.append({"id": "myths", "title": f"3 things people get wrong about {topic}",
                   "why": "Correcting common misunderstandings makes a strong hook — check each claim against the sources." +
                          (f" Podcasts are discussing it ({len(pods)} recent episodes)." if pods else ""), "evidence": [p["url"] for p in pods[:2]]})
    return angles


# --------------------------------------------------------------------------------------- briefs


def template_brief(req: dict[str, Any]) -> dict[str, Any]:
    """A complete, usable brief without any AI — structure from the platform and production mode, facts from the evidence."""
    topic, angle = req.get("topic", "").strip(), (req.get("angle") or "").strip() or req.get("topic", "")
    platform = PLATFORMS.get(req.get("platform", "tiktok"), PLATFORMS["tiktok"])
    production = req.get("production", "phone")
    audience = req.get("audience", "").strip() or "a general audience"
    place = req.get("country_name", "")
    ev = req.get("evidence", [])[:6]
    facts = [e for e in ev if e.get("title") and e.get("source") != "wikipedia"] or [e for e in ev if e.get("title")]
    short = platform["seconds"] <= 90
    first = facts[0]["title"] if facts else topic
    hooks = [
        f"Most people in {place or 'the world'} have no idea what's happening with {topic} — here's the 30-second version." if short
        else f"{topic} is everywhere right now. By the end of this video you'll understand why — and what it means for you.",
        f"Stop scrolling if you care about {topic}.",
        f"I looked at what everyone's watching and reading about {topic}. Here's what stood out: {first[:80]}",
    ]
    beats = ([("0–2s", "Hook", hooks[0]), ("2–10s", "Context", f"One line on what {topic} is, for {audience}."),
              ("10–35s", "The point", f"Deliver the angle: {angle}. Use one concrete example from the sources."),
              ("35–50s", "Proof", "Show a headline, number or clip from the evidence (with the source on screen)."),
              ("last 5s", "Payoff + call to action", "One-sentence takeaway, then ask a question people want to answer in comments.")]
             if short else
             [("0:00–0:30", "Cold open", hooks[0]), ("0:30–2:00", "Background", f"What {topic} is and why it matters to {audience}."),
              ("2:00–6:00", "Main story", f"The angle: {angle}. Walk through 2–3 examples from the sources, in date order."),
              ("6:00–9:00", "What it means", f"Implications for people in {place or 'your audience'}; address one common misunderstanding."),
              ("9:00–end", "Wrap-up", "Recap in three bullets; invite questions; point to the sources in the description.")])
    if production == "ai":
        shots = [{"shot": f"Shot {i + 1}", "what": b[2][:120],
                  "how": f"AI video prompt: cinematic {('vertical 9:16' if '9:16' in platform['ratio'] else 'wide 16:9')} shot illustrating "
                         f"“{b[1].lower()}” for a story about {topic}; clean, realistic lighting; no text, no logos, no real people's likeness."}
                 for i, b in enumerate(beats)]
        notes = "Generate each shot separately, then add the voice-over and captions in your editor. Don't generate real people, brands or news footage — show real sources as screenshots with credit instead."
    elif production == "voiceover":
        shots = [{"shot": f"Shot {i + 1}", "what": b[2][:120], "how": "Screen recording of the source, a simple slide, or licensed stock footage; highlight the key words."}
                 for i, b in enumerate(beats)]
        notes = "Record the voice-over first, then cut visuals to it. Use only stock footage and music you're licensed to use."
    elif production == "talking":
        shots = [{"shot": f"Shot {i + 1}", "what": b[2][:120],
                  "how": "Medium close-up at eye level; switch to a tighter crop on the key line; cut in a screenshot of the source for the proof beat."}
                 for i, b in enumerate(beats)]
        notes = "Face a window for soft light; keep the phone at eye level; record a few takes of the hook."
    else:
        shots = [{"shot": f"Shot {i + 1}", "what": b[2][:120], "how": h}
                 for i, (b, h) in enumerate(zip(beats, ["Handheld close-up, move toward the camera on the first word",
                                                        "Cutaway: the place or object the story is about",
                                                        "You on camera, eye level, natural light",
                                                        "Screenshot of the source (headline/number) with the outlet name visible",
                                                        "Back to you, smile or reaction, freeze-frame for the question"]))]
        notes = "Shoot vertical; use the back camera for quality; clip-on mic or quiet room; film extra B-roll of your hands, the location, or the object."
    words = re.findall(r"[A-Za-z]{4,}", topic)
    tags = ["#" + "".join(w.capitalize() for w in words[:3])] if words else []
    if place:
        tags.append("#" + re.sub(r"[^A-Za-z]", "", place))
    tags += ["#LearnOnTikTok" if req.get("platform") == "tiktok" else "#Explained"]
    return {
        "title": angle, "topic": topic, "platform": platform["label"], "format": f"{platform['ratio']}, {platform['length']}",
        "audience": audience, "production": PRODUCTIONS.get(production, production), "hooks": hooks,
        "outline": [{"time": t, "beat": b, "content": c} for t, b, c in beats],
        "script": [f"{b}: {c}" for _t, b, c in beats],
        "shots": shots, "on_screen_text": [b[1] for b in beats],
        "caption": f"{angle} — sources in the comments. What do you think?", "hashtags": tags,
        "platform_notes": platform["notes"], "production_notes": notes,
        "sources": [{"title": e["title"], "url": e["url"], "date": e.get("date", ""), "source": e.get("source", "")} for e in ev],
        "checklist": ["Check every fact against the linked source before posting.",
                      "Credit sources on screen or in the caption.",
                      "Use only music, footage and images you have the right to use.",
                      "Label AI-generated visuals where the platform requires it."],
        "script_is_draft": True,
        "generated_by": "templates",
    }


BRIEF_PROMPT = """You are an experienced short-form video producer and researcher.
Write a production brief as JSON for a creator. Use ONLY facts found in the evidence below; if something isn't supported
by the evidence, don't state it as fact. Keep the language plain and the hook genuinely interesting, not clickbait.

Creator's choices:
- Topic: {topic}
- Angle: {angle}
- Audience: {audience}
- Country: {country}
- Platform: {platform} ({ratio}, {length})
- Production: {production}
- Language for the script: {language}

Evidence (title — source — date — link):
{evidence}

Return ONLY a JSON object with exactly these keys:
"title" (string), "hooks" (3 strings), "outline" (list of {{"time","beat","content"}}), "script" (list of strings — the spoken lines),
"shots" (list of {{"shot","what","how"}} — for AI-generated video, "how" is a ready-to-use generation prompt; for filming, camera framing and movement),
"on_screen_text" (list of strings), "caption" (string), "hashtags" (list of strings), "production_notes" (string),
"facts_to_check" (list of strings, each naming which source supports it)."""


async def ai_brief(req: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any]:
    provider = settings.get("llm_provider", "none")
    platform = PLATFORMS.get(req.get("platform", "tiktok"), PLATFORMS["tiktok"])
    evidence = "\n".join(f"- {e.get('title')} — {e.get('source')} — {e.get('date') or 'undated'} — {e.get('url')}"
                         for e in req.get("evidence", [])[:12]) or "- (no evidence selected)"
    prompt = BRIEF_PROMPT.format(topic=req.get("topic", ""), angle=req.get("angle", ""), audience=req.get("audience") or "general audience",
                                 country=req.get("country_name") or "any", platform=platform["label"], ratio=platform["ratio"],
                                 length=platform["length"], production=PRODUCTIONS.get(req.get("production", "phone"), "filming"),
                                 language=req.get("language") or "English", evidence=evidence)
    key, model = (settings.get("llm_api_key") or "").strip(), (settings.get("llm_model") or "").strip()
    async with httpx.AsyncClient(timeout=120) as c:
        if provider == "anthropic":
            r = await c.post("https://api.anthropic.com/v1/messages", headers={
                "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                json={"model": model or "claude-sonnet-5-5", "max_tokens": 3000, "messages": [{"role": "user", "content": prompt}]})
            r.raise_for_status()
            text = "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text")
        elif provider == "openai":
            base = (settings.get("llm_base_url") or "https://api.openai.com/v1").rstrip("/")
            headers = {"Authorization": f"Bearer {key}"} if key else {}
            r = await c.post(f"{base}/chat/completions", headers=headers, json={
                "model": model or "gpt-4o-mini", "temperature": 0.7, "messages": [{"role": "user", "content": prompt}]})
            r.raise_for_status()
            text = r.json()["choices"][0]["message"]["content"]
        else:
            raise ValueError("No AI writer is set up.")
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        raise ValueError("The AI didn't return a brief in the expected format.")
    data = json.loads(match.group(0))
    base = template_brief(req)                       # keep structure/sources/checklist; let the AI fill the writing
    for k in ("title", "hooks", "outline", "script", "shots", "on_screen_text", "caption", "hashtags", "production_notes"):
        if data.get(k):
            base[k] = data[k]
    if data.get("facts_to_check"):
        base["checklist"] = [f"Check: {f}" for f in data["facts_to_check"]] + base["checklist"][1:]
    base["script_is_draft"] = False
    base["generated_by"] = f"{provider}:{model or 'default'}"
    return base


async def make_brief(req: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any]:
    if settings.get("llm_provider", "none") in ("anthropic", "openai"):
        try:
            return await ai_brief(req, settings)
        except (httpx.HTTPError, ValueError, KeyError, json.JSONDecodeError) as exc:
            brief = template_brief(req)
            brief["warning"] = f"The AI writer didn't answer ({str(exc)[:120]}), so this brief uses built-in templates."
            return brief
    return template_brief(req)


def brief_html(b: dict[str, Any]) -> tuple[str, list[str]]:
    """Render a brief as safe XHTML (for EPUB/reader/print) and as plain paragraphs."""
    from .epub_builder import clean_xml_text as x

    parts: list[str] = [f"<p><b>Platform:</b> {x(b['platform'])} — {x(b['format'])}<br/><b>Audience:</b> {x(b['audience'])}<br/>"
                        f"<b>Production:</b> {x(b['production'])}</p>"]
    parts.append("<h2>Hook options</h2><ol>" + "".join(f"<li>{x(h)}</li>" for h in b["hooks"]) + "</ol>")
    parts.append("<h2>Outline</h2><table><tr><th>Time</th><th>Beat</th><th>What happens</th></tr>" +
                 "".join(f"<tr><td>{x(o.get('time', ''))}</td><td>{x(o.get('beat', ''))}</td><td>{x(o.get('content', ''))}</td></tr>" for o in b["outline"]) + "</table>")
    parts.append(f"<h2>{'Talking points' if b.get('script_is_draft') else 'Script'}</h2>" + "".join(f"<p>{x(s)}</p>" for s in b["script"]))
    parts.append("<h2>Shot list</h2><ol>" + "".join(f"<li><b>{x(s.get('what', ''))}</b><br/>{x(s.get('how', ''))}</li>" for s in b["shots"]) + "</ol>")
    parts.append("<h2>On-screen text</h2><ul>" + "".join(f"<li>{x(t)}</li>" for t in b["on_screen_text"]) + "</ul>")
    parts.append(f"<h2>Caption</h2><p>{x(b['caption'])}</p><p>{x(' '.join(b['hashtags']))}</p>")
    parts.append(f"<h2>Notes</h2><p>{x(b.get('platform_notes', ''))}</p><p>{x(b.get('production_notes', ''))}</p>")
    parts.append("<h2>Before you post</h2><ul>" + "".join(f"<li>{x(c)}</li>" for c in b["checklist"]) + "</ul>")
    parts.append("<h2>Sources</h2><ol>" + "".join(
        f'<li><a href="{escape(s["url"], quote=True)}">{x(s["title"])}</a> — {x(s.get("source", ""))} {x(s.get("date", ""))}</li>'
        for s in b["sources"] if s.get("url", "").startswith(("http://", "https://"))) + "</ol>")
    from .htmlkit import html_to_paragraphs

    html = "".join(parts)
    return html, html_to_paragraphs(html)
