# Gleaner

**Search everything, keep what matters.** Gleaner is a free, open-source app with one search across open video, music, podcasts, live radio, books, news and Wikipedia, where everything plays or opens in place. It also saves novels and serials, articles and news, Wikipedia, podcasts, public-domain films and music, files linked from a page, and exact copies of pages. Everything goes straight to your own computer, ready to read, listen to, search or feed to local AI and text-to-speech tools.

It runs on your computer and opens as a web page in your browser. It reads sites through your own Chrome, so your logins work and you can complete "verify you are human" checks yourself.

![Gleaner's library](docs/assets/library.webp)

## Create: research for creators

For TikTokers, YouTubers, podcasters and anyone making content. Work through three steps:

1. **Who and where:** pick an audience, a country and a platform (TikTok, Shorts, Reels, YouTube, X or podcast).
2. **Look at the evidence:**
   - Leave the topic empty to see what people in that country are reading on Wikipedia, watching on YouTube and listening to on podcasts today.
   - Or type a topic to see:
     - its interest trend (Wikipedia views, this week vs last);
     - the top YouTube videos on it from the last 30 days;
     - news coverage from that country's press;
     - podcast episodes about it.
   - Every example has a date and a source link. Tick the ones you want to use, then choose one of the suggested angles, each with the reason it's suggested.
3. **Get a production brief:**
   - The brief includes hook options, an outline with timings, a script, a shot list, on-screen text, a caption with hashtags, and a "before you post" checklist with the sources.
   - Choose how you'll make it: **filming on a phone**, **AI-generated video** (each shot becomes a ready-to-use generation prompt), **voice-over with visuals**, or **talking to camera**.
   - Briefs work with no AI, using built-in templates. Add an AI writer in Settings for full scripts: Claude, OpenAI, or a free local model through Ollama.
   - Save briefs to the library, or export them as PDF, Markdown or EPUB.

Trend data comes only from official public sources: Wikimedia's per-country page views, the YouTube Data API (free key), Apple's podcast charts and GDELT news. TikTok and Instagram don't offer public trend data to apps.

## Discover: one search for watching, listening and reading

Type anything and Gleaner searches these official, public sources at the same time, showing the results as rows you can play or open without leaving the app:

| Watch | Listen | Read | Look |
|---|---|---|---|
| YouTube (free API key) · PeerTube · Internet Archive · Dailymotion | Podcasts (Apple directory) · 30,000+ live radio stations · Openverse sounds | Wikipedia · Project Gutenberg books · world news (GDELT) | Wikimedia Commons · Openverse images |

- **Pasted links play in their official players**, inside Gleaner: YouTube, TikTok, Instagram, X, Spotify, SoundCloud, Vimeo, Dailymotion and Twitch. Nothing is copied off those platforms.
- **Keep what you like:**
  - Save videos, stations and tracks to your **Watch & listen list**.
  - Save articles as e-books, and subscribe to podcasts.
  - Download public-domain films, books and Creative Commons media, each with its licence note.
  - Download PeerTube videos when the uploader allows it.
- **YouTube** needs a free API key from Google. Settings → Discover explains how in two steps. Without one, everything else still works.

## What it can keep

| Paste… | You get |
|---|---|
| A novel or serial's contents page (WTR-LAB and most novel/serial sites) | The chapters you choose, in order, as EPUB / Markdown / text / JSON / print-ready HTML. It can check for new chapters daily. |
| A page with no chapter list | Gleaner starts there and follows the "Next" links. |
| An article | Clean text without menus or ads (Mozilla Readability), as an e-book. |
| A news site's RSS/Atom feed | A digest e-book of the newest articles. It uses the feed's own full text when available, and can make a new digest every day. |
| A Wikipedia article | That article plus the articles it links to (0–3 levels), via the official API, as one offline book with the CC BY-SA credit. |
| A podcast feed, or a search by name | Episodes as normal audio files. New episodes can download automatically. |
| An Internet Archive item, or a search | Public-domain / openly licensed films, music, radio, audiobooks and books. Each file gets a `.license.txt`. |
| A Wikimedia Commons search | Freely licensed photos, audio and video, with credit lines. |
| Any page → **Find files** | A list of the images, PDFs, documents, archives and directly linked audio/video on the page. You pick what to save. |
| Any page → **Exact copy** | Full-page screenshot, PDF, single-file `.mhtml` and readable text. |
| Any page → **Whole site section** | Every page under that address (respecting robots.txt), as `.mhtml` copies plus one e-book. |
| A direct file link | The file. |

Other things it does:
- **Built-in reader** with light, sepia and night themes, font size controls and read-aloud.
- **Audiobooks** made offline with your computer's own voices.
- **Name fixes** for machine translations: fix a name once and it's used in the reader, every export and audiobooks.
- **Full-text search** across everything you've saved.
- **Live progress** with a stalk per chapter, a chime and an optional desktop alert when a site needs you.
- **Resumes** where it stopped, because every chapter and file is saved the moment it arrives.
- **"+ Gleaner" bookmarklet** that sends the page you're on into the app.

## What it deliberately doesn't do

Gleaner is for your own offline reading and for media that's free to share.

- It does not download from streaming services (YouTube, TikTok, Netflix, Spotify, Apple Music, Instagram and the like). It plays them in their official embedded players and lets you save the link.
- It does not get around paywalls, logins you don't have, DRM or copy protection.
- It does not solve CAPTCHAs or "verify you are human" checks. It waits for you to do it.
- It does not ignore robots.txt when mirroring a site.
- By default it waits about 30 seconds between novel chapters.

Please respect each site's terms of use and the people who write and translate what you read.

## Install

You need **Python 3.10+** and **Google Chrome** (or Microsoft Edge).

### Windows
1. Install Python from python.org and tick **"Add python.exe to PATH"**.
2. Download this repository as a ZIP (green **Code** button → **Download ZIP**) and unzip it.
3. In the unzipped folder, click the address bar, type `powershell`, press Enter, and run:
   ```
   python -m pip install -r requirements.txt
   ```
4. From now on, just **double-click `Gleaner.bat`**. To get a desktop icon, right-click it → **Show more options → Send to → Desktop (create shortcut)**.

### macOS
```
cd ~/Downloads/gleaner        # wherever you unzipped it
python3 -m pip install -r requirements.txt
```
Then double-click **`Gleaner.command`**. The first time, macOS may ask: right-click → **Open**.

### Linux
```
cd gleaner
python3 -m pip install -r requirements.txt
sudo apt install espeak-ng    # optional, for audiobooks
./gleaner.sh
```

Gleaner opens at **http://127.0.0.1:7878** and stores everything in a folder called **Gleaner Library** in your home folder. To use another folder, run it with `--library "D:\Books"` or set the `GLEANER_LIBRARY` environment variable. Optional extras: `pip install -r requirements-optional.txt` adds smaller MP3 audiobooks (`lameenc`) and the test runner.

The window that opens with Gleaner is the app running. Close it, or press Ctrl+C in it, to stop Gleaner.

## How the browser part works

When a job needs a browser, Gleaner starts Chrome with remote debugging on a **separate profile** (`%LOCALAPPDATA%\wtr-chrome` on Windows, `~/.wtr-chrome` elsewhere) and connects to it. The first time, log in to the sites you use in that Chrome window. The profile keeps your logins for next time.

You can also start that Chrome yourself:

```
# Windows (PowerShell)
& "C:\Program Files\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --user-data-dir="$env:LOCALAPPDATA\wtr-chrome"
# macOS
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --remote-debugging-port=9222 --user-data-dir="$HOME/.wtr-chrome"
# Linux
google-chrome --remote-debugging-port=9222 --user-data-dir="$HOME/.wtr-chrome"
```

Chrome 136+ ignores `--remote-debugging-port` on your everyday profile, which is why a separate one is used. While that port is open, programs on your computer could control that Chrome window, so close it when you're done. In **Settings** you can switch to *Playwright's own Chromium window* instead (run `python -m playwright install chromium` once).

When a site shows a security check, Gleaner chimes, shows a banner, and waits. Complete the check in Chrome and the download continues by itself.

## Daily updates

Turn on **Settings → Daily updates** and follow a book, feed or podcast (toggle on its page). New content downloads each day while Gleaner is open.

To run updates even when Gleaner is closed, schedule this command:

```
python -m gleaner check
```

- **Windows (Task Scheduler):** `schtasks /Create /SC DAILY /ST 07:30 /TN "Gleaner update" /TR "cmd /c cd /d C:\path\to\gleaner && python -m gleaner check"`
- **macOS/Linux (cron):** `30 7 * * * cd /path/to/gleaner && python3 -m gleaner check`

## Your files

```
Gleaner Library/
  settings.json
  items/<name>-<id>/
    item.json                 metadata, chapter list, file manifest
    chapters/0001.json|.md    text items: one file per chapter/article/page
    files/…                   downloaded files (podcasts, media, page copies)
    audio/0001 ….mp3          audiobook chapters + playlist.m3u
    exports/…                 EPUB, Markdown, TXT, JSON, HTML, ZIP
```

Each `chapters/0001.json` has `chapter_number`, `title`, `url`, `paragraphs`, `raw_text` and (when available) clean `html`. That makes it easy to feed into local AI or TTS tools.

## Command-line downloader

The original WTR-LAB command-line downloader is still included:

```
python -m gleaner.core --url "https://wtr-lab.com/en/novel/12345/some-novel" --start 1 --end 50
python -m gleaner.core --url "…" --debug-network      # inspect the site's API responses
```

## For developers

```
pip install -r requirements.txt pytest
python -m pytest -q
python -m gleaner --no-browser --port 7878
```

- `gleaner/server.py`: local API (Starlette) with live Server-Sent Events. It only answers requests for `127.0.0.1`/`localhost`. Every change request needs the `X-Gleaner: 1` header and cross-site origins are refused, so other websites can't drive it.
- `gleaner/jobs.py`: job queue in three lanes (browser, network, local), with pacing, countdowns and security-check events.
- `gleaner/ideas.py`: Create. Country signals, topic evidence, angle suggestions and production briefs (templates or an AI writer).
- `gleaner/discover.py`: the Discover sources (official public APIs) and the official-player embeds for pasted links.
- `gleaner/modes/`: one module per kind of thing to keep (`book`, `articles`, `wiki`, `podcast`, `media`, `files`, `archive`, `mirror`).
- `gleaner/core.py`: the WTR-LAB engine (API interception, glossary handling, Cloudflare and in-page security-check guard).
- `gleaner/pagekit.py`: guarded navigation, Readability extraction, link discovery and next-link detection.
- `gleaner/web/`: the app, written in plain HTML, CSS and JavaScript with no build step.
- `docs/`: the project website. Turn on GitHub Pages for the `docs/` folder and the GitHub links fill themselves in.

### Adding support for a tricky site
Most sites work with the generic adapter. If one doesn't:
1. Add its chapter-text container to `CONTENT_SELECTORS` in `gleaner/pagekit.py`.
2. Or write an adapter like the WTR-LAB one: an `analyze()` that returns the chapter list and a fetch function. Then route its host in `gleaner/modes/book.py`.

## Licence

MIT. Gleaner bundles [Mozilla Readability](https://github.com/mozilla/readability) (Apache 2.0) and uses [Playwright](https://playwright.dev/), [EbookLib](https://github.com/aerkalov/ebooklib), [Starlette](https://www.starlette.io/) and [HTTPX](https://www.python-httpx.org/).
