/* Gleaner web app — no build step, no dependencies. */
"use strict";

// ------------------------------------------------------------------ tiny helpers
const $ = (sel, el = document) => el.querySelector(sel);
const $$ = (sel, el = document) => Array.from(el.querySelectorAll(sel));

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "html") el.innerHTML = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
    else if (k === "dataset") Object.assign(el.dataset, v);
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}
const svg = (d) => { const s = document.createElementNS("http://www.w3.org/2000/svg", "svg"); s.setAttribute("viewBox", "0 0 24 24"); s.innerHTML = d; return s; };
const ICON = {
  play: '<path d="M7 5l12 7-12 7z"/>', book: '<path d="M4 5a2 2 0 012-2h13v16H6a2 2 0 00-2 2z"/><path d="M4 19V5"/>',
  down: '<path d="M12 4v12M6 11l6 6 6-6M5 20h14"/>', folder: '<path d="M3 6h7l2 2h9v11H3z"/>', refresh: '<path d="M20 11a8 8 0 10-2.3 5.7M20 4v7h-7"/>',
  stop: '<rect x="6" y="6" width="12" height="12" rx="2"/>', trash: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>', voice: '<path d="M12 3v12M8 8v4M16 8v4M4 10v0M20 10v0M9 21h6"/>',
  back: '<path d="M15 5l-7 7 7 7"/>', search: '<circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/>', check: '<path d="M5 12l5 5 9-10"/>',
};
const icon = (name) => svg(ICON[name] || "");

const fmtNum = (n) => (n || 0).toLocaleString();
function fmtBytes(n) {
  if (!n) return "—";
  const u = ["B", "KB", "MB", "GB", "TB"]; let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${i ? n.toFixed(1) : n} ${u[i]}`;
}
function timeAgo(ts) {
  if (!ts) return "";
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return new Date(ts * 1000).toLocaleDateString();
}
function fmtDuration(s) {
  s = Math.max(0, Math.round(s));
  const m = Math.floor(s / 60), r = s % 60;
  return m ? `${m}:${String(r).padStart(2, "0")}` : `${r}s`;
}
const KIND = { brief: "Brief", links: "Watch list", book: "Book", articles: "Articles", wiki: "Wikipedia", mirror: "Website", files: "Files", podcast: "Podcast", media: "Free media", archive: "Page copy" };
const JOBKIND = { book: "Book", articles: "Articles", wiki: "Wikipedia", archive: "Exact copy", scan: "Find files", download_files: "Files", podcast: "Podcast", ia_item: "Internet Archive", mirror: "Whole site", audiobook: "Audiobook", check: "Check for new" };
const TEXT_KINDS = new Set(["book", "articles", "wiki", "mirror", "brief"]);
const store = { jobs: new Map(), state: null, items: null, challenge: null };

async function api(path, { method = "GET", body } = {}) {
  const res = await fetch(path, {
    method, headers: { "X-Gleaner": "1", ...(body !== undefined ? { "Content-Type": "application/json" } : {}) },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  let data = {};
  try { data = await res.json(); } catch (e) { /* empty body */ }
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}
function toast(message, bad = false, ms = 4200) {
  const t = h("div", { class: "toast" + (bad ? " bad" : ""), role: "status" }, message);
  $("#toasts").append(t);
  setTimeout(() => t.remove(), ms);
}
const store_get = (k, d) => { try { const v = localStorage.getItem("gleaner:" + k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } };
const store_set = (k, v) => { try { localStorage.setItem("gleaner:" + k, JSON.stringify(v)); } catch (e) { /* private mode */ } };

// ------------------------------------------------------------------ stalk row (signature element)
function stalks(job, max = 240) {
  const units = job.units || [];
  const wrap = h("div", { class: "stalks", role: "img", "aria-label": `${job.done || 0} of ${job.total || units.length} done` });
  if (!units.length) {
    if (["done", "failed", "cancelled"].includes(job.status)) return h("div");
    for (let i = 0; i < 24; i++) wrap.append(h("i", { dataset: { s: job.status === "done" ? "ok" : (i === 0 && job.status !== "queued" ? "active" : "pending") } }));
    return wrap;
  }
  const per = Math.ceil(units.length / max);
  const rank = { active: 4, fail: 3, pending: 2, skip: 1, ok: 0 };
  for (let i = 0; i < units.length; i += per) {
    let best = "ok";
    for (const u of units.slice(i, i + per)) { const s = job.unit_state[u] || "pending"; if (rank[s] > rank[best]) best = s; }
    wrap.append(h("i", { dataset: { s: best }, title: per === 1 ? units[i] : `${units[i]}–${units[Math.min(i + per, units.length) - 1]}` }));
  }
  return wrap;
}

// ------------------------------------------------------------------ chime + alerts for security checks
let audioCtx = null;
function chime() {
  if (!store_get("sound", true)) return;
  try {
    audioCtx = audioCtx || new AudioContext();
    const now = audioCtx.currentTime;
    [659.25, 880].forEach((f, i) => {
      const o = audioCtx.createOscillator(), g = audioCtx.createGain();
      o.frequency.value = f; o.type = "sine";
      g.gain.setValueAtTime(0.0001, now + i * 0.18); g.gain.exponentialRampToValueAtTime(0.25, now + i * 0.18 + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, now + i * 0.18 + 0.5);
      o.connect(g).connect(audioCtx.destination); o.start(now + i * 0.18); o.stop(now + i * 0.18 + 0.55);
    });
  } catch (e) { /* audio unavailable */ }
}
let challengeShown = null;
function updateChallenge() {
  const active = [...store.jobs.values()].find((j) => j.status === "challenge");
  const reason = active ? active.challenge : store.challenge;
  const box = $("#challenge");
  if (reason && challengeShown !== reason) {
    challengeShown = reason;
    $("#challenge-text").textContent = reason;
    box.hidden = false;
    chime();
    document.title = "⚠ Check needed · Gleaner";
    if ("Notification" in window && Notification.permission === "granted") {
      try { new Notification("Gleaner needs you in Chrome", { body: reason, tag: "gleaner-challenge" }); } catch (e) { /* ignore */ }
    }
  } else if (!reason && challengeShown) {
    challengeShown = null;
    box.hidden = true;
    document.title = "Gleaner";
  }
}
$("#challenge-dismiss").addEventListener("click", () => { $("#challenge").hidden = true; });

// ------------------------------------------------------------------ live events
function connectEvents() {
  const es = new EventSource("/api/events");
  es.onmessage = (msg) => {
    const ev = JSON.parse(msg.data);
    if (ev.type === "hello") { store.jobs.clear(); ev.jobs.forEach((j) => store.jobs.set(j.id, j)); refreshChrome(); route.current?.onJobs?.(); }
    else if (ev.type === "job") {
      const before = store.jobs.get(ev.job.id);
      store.jobs.set(ev.job.id, ev.job);
      if (before && before.status !== ev.job.status && ["done", "failed"].includes(ev.job.status)) jobFinished(ev.job);
      refreshChrome(); route.current?.onJobs?.(ev.job);
    } else if (ev.type === "library") { store.items = null; route.current?.onLibrary?.(); refreshBadges(); }
    else if (ev.type === "challenge") { store.challenge = ev.reason; updateChallenge(); }
    else if (ev.type === "challenge_cleared") { store.challenge = null; updateChallenge(); }
  };
  es.onerror = () => { es.close(); setTimeout(connectEvents, 2500); };
}
const waiters = new Map();
function jobFinished(job) {
  const w = waiters.get(job.id); if (w) { waiters.delete(job.id); w(job); }
  if (job.status === "failed") toast(`${job.title}: ${job.error}`, true, 7000);
  else if (route.name !== "activity") toast(`${job.title} — ${job.result}`);
}
const waitJob = (id) => new Promise((resolve) => {
  const j = store.jobs.get(id);
  if (j && ["done", "failed", "cancelled"].includes(j.status)) resolve(j); else waiters.set(id, resolve);
});
async function runJob(kind, params, title) {
  const res = await api("/api/jobs", { method: "POST", body: { kind, params, title } });
  store.jobs.set(res.job.id, res.job);
  refreshChrome();
  return res.job;
}

// ------------------------------------------------------------------ rail
function refreshChrome() {
  const jobs = [...store.jobs.values()];
  const active = jobs.filter((j) => ["queued", "running", "challenge"].includes(j.status));
  const badge = $("#activity-badge");
  badge.hidden = !active.length; badge.textContent = active.length;
  const running = active.find((j) => j.status !== "queued");
  const mini = $("#mini-job");
  if (running) {
    mini.hidden = false;
    mini.replaceChildren(h("div", { class: "t" }, running.title), stalks(running, 60));
    mini.onclick = () => { location.hash = "#/activity"; };
  } else mini.hidden = true;
  updateChallenge();
}
async function refreshBadges() {
  try {
    const data = await api("/api/items");
    store.items = data;
    const b = $("#library-badge");
    b.hidden = !data.stats.new; b.textContent = data.stats.new;
  } catch (e) { /* offline */ }
}
async function refreshState() {
  try {
    store.state = await api("/api/state");
    const b = store.state.browser;
    const dot = $("#browser-dot");
    dot.className = "browser-dot " + (b.connected ? "ok" : b.chrome_listening ? "warn" : "");
    dot.querySelector("span").textContent = b.connected ? "Browser connected" : b.chrome_listening ? "Chrome ready" : "Browser not started";
    dot.title = b.error || (b.mode === "cdp" ? `Your Chrome at ${b.cdp_url}` : "Separate Gleaner window");
  } catch (e) { /* server restarting */ }
}
$("#browser-dot").addEventListener("click", async () => {
  toast("Starting the browser…");
  try { await api("/api/browser/start", { method: "POST" }); toast("Browser connected."); } catch (e) { toast(e.message, true, 9000); }
  refreshState();
});

// ------------------------------------------------------------------ router
const route = { name: "", current: null };
const routes = {};
function parseHash() {
  const raw = location.hash.replace(/^#\/?/, "") || "discover";
  const [path, query] = raw.split("?");
  const parts = path.split("/").filter(Boolean);
  return { parts, query: new URLSearchParams(query || "") };
}
async function render() {
  const { parts, query } = parseHash();
  let name = parts[0] || "discover";
  if (name === "media") name = "discover";
  if (name === "library" && parts[1]) name = "item";
  if (name === "read") { openReader(parts[1], Number(parts[2] || 0)); if (route.current) return; name = "library"; }
  else closeReader(false);
  $$(".rail nav a").forEach((a) => a.classList.toggle("on", a.dataset.nav === (name === "item" ? "library" : name)));
  closeViewer();
  const view = $("#view");
  route.name = name;
  route.current = null;
  const ctl = await (routes[name] || routes.discover)(parts, query);
  route.current = ctl;
  view.replaceChildren(ctl.el);
  view.focus({ preventScroll: true });
  window.scrollTo(0, 0);
}
window.addEventListener("hashchange", render);

// ------------------------------------------------------------------ Collect
const MODES = {
  book: ["Book or serial", "Chapters in order, as an e-book"],
  article: ["Article", "Just the readable text, as an e-book"],
  archive: ["Exact copy", "Screenshot, PDF and a single-file copy of the page"],
  scan: ["Files on this page", "Choose images, documents, audio and video to save"],
  mirror: ["Whole site section", "Every linked page, for offline reading"],
};
const FORMAT_LABEL = { epub: "EPUB e-book", md: "Markdown", txt: "Plain text", json: "JSON", html: "Print-ready page (save as PDF)" };

function formatPicker(defaults = ["epub"]) {
  const box = h("div", { class: "chips", role: "group", "aria-label": "Formats" });
  for (const [fmt, label] of Object.entries(FORMAT_LABEL)) {
    box.append(h("button", { type: "button", class: "chip", "aria-pressed": String(defaults.includes(fmt)), dataset: { fmt },
      onclick: (e) => { const b = e.currentTarget; b.setAttribute("aria-pressed", String(b.getAttribute("aria-pressed") !== "true")); } }, label));
  }
  box.value = () => $$("[aria-pressed=true]", box).map((b) => b.dataset.fmt);
  return h("div", { class: "field" }, h("span", {}, "Save as"), box);
}
function followToggle(label, checked = false) {
  const input = h("input", { type: "checkbox", checked });
  const el = h("label", { class: "toggle" }, input, h("span", {}, label));
  el.value = () => input.checked;
  return el;
}
const numInput = (attrs) => h("input", { type: "number", min: "1", ...attrs });
const loading = (text) => h("div", { class: "panel" }, h("p", { class: "muted" }, text));

const GUIDE = [
  ["Novels and serials", "Paste the contents page. Pick a chapter range; new chapters can download daily."],
  ["Articles and news", "Any article becomes clean text. A news feed becomes a daily digest e-book."],
  ["Wikipedia", "An article and the pages it links to, as one offline book with credits."],
  ["Podcasts", "Paste a feed or search by name. Episodes download as normal audio files."],
  ["Files on a page", "Images, PDFs, documents and linked audio or video — you choose which."],
  ["Exact copies", "A screenshot, PDF and single-file copy of any page, or a whole docs site."],
];
routes.collect = async (parts, query) => {
  const input = h("input", { type: "url", placeholder: "Paste a link — a novel, article, Wikipedia page, podcast feed or any page", "aria-label": "Link", autocomplete: "off", spellcheck: "false" });
  const go = h("button", { class: "btn gold", type: "submit" }, "Look it up");
  const out = h("div");
  const form = h("form", { class: "linkbar", onsubmit: (e) => { e.preventDefault(); detect(); } }, input, go);
  const examples = h("div", { class: "examples" }, h("span", {}, "Try:"),
    ...[["A Wikipedia article", "https://en.wikipedia.org/wiki/Gleaning"],
        ["A public-domain film", "https://archive.org/details/night_of_the_living_dead"],
        ["A news feed", "https://feeds.bbci.co.uk/news/world/rss.xml"]]
      .map(([label, url]) => h("button", { type: "button", onclick: () => { input.value = url; detect(); } }, label)));
  const el = h("div", { class: "page" },
    h("div", { class: "collect-hero" },
      h("h1", {}, "Gather anything worth keeping"),
      h("p", { class: "lede" }, "Paste a link. Gleaner works out what it is — a serial, an article, a Wikipedia page, a podcast, a page full of files — and saves it to your library to read, listen to or keep offline.")),
    form, examples, out,
    h("div", { class: "guide" }, GUIDE.map(([t, d]) => h("div", {}, h("b", {}, t), h("span", {}, d)))));

  async function detect() {
    const url = input.value.trim();
    if (!url) { input.focus(); return; }
    go.disabled = true;
    out.replaceChildren(loading("Looking at the link…"));
    try {
      const d = await api("/api/detect", { method: "POST", body: { url } });
      input.value = d.url;
      out.replaceChildren(await panelFor(d));
    } catch (e) {
      out.replaceChildren(h("div", { class: "panel" }, h("div", { class: "note bad" }, e.message)));
    } finally { go.disabled = false; }
  }
  const pre = query.get("url");
  if (pre) { input.value = pre; setTimeout(detect, 0); }
  else setTimeout(() => input.focus(), 50);
  return { el };
};

async function panelFor(d) {
  const kindline = (label) => h("div", { class: "kindline" }, "Looks like", h("b", {}, label));
  if (d.kind === "streaming") {
    const card = d.card;
    return h("div", { class: "panel" }, kindline(card ? `a ${card.provider} link` : "a streaming service"),
      card && card.thumb ? h("img", { src: card.thumb, alt: "", referrerpolicy: "no-referrer", style: { width: "260px", borderRadius: "10px", display: "block", marginBottom: "14px" } }) : null,
      card ? h("h3", {}, card.title) : null,
      h("div", { class: card ? "note calm" : "note bad", style: { marginTop: "10px" } }, d.message),
      h("div", { class: "actions" },
        card && h("button", { class: "btn gold", type: "button", onclick: () => openViewer(card) }, icon("play"), "Play here"),
        card && h("button", { class: "btn ghost", type: "button", onclick: () => saveResult(card) }, "Save to my list"),
        h("a", { class: "btn ghost", href: "#/discover" }, "Search Discover")));
  }
  if (d.kind === "wiki") return wikiPanel(d, kindline("a Wikipedia article"));
  if (d.kind === "ia_item") return iaPanel(d, kindline("an Internet Archive item"));
  if (d.kind === "feed") return feedPanel(d, kindline(`a news feed — ${d.title} (${d.entries} articles)`));
  if (d.kind === "podcast") return podcastPanel(d, kindline(`a podcast — ${d.title} (${d.entries} episodes)`));
  if (d.kind === "file") return filePanel(d, kindline(`a ${d.category} file`));
  if (d.kind === "book") return bookPanel(d.url, kindline("a novel"));
  // generic page: let the person choose
  const body = h("div", { style: { marginTop: "26px" } });
  const panel = h("div", { class: "panel" }, kindline("a web page"), h("h3", {}, "What would you like to keep?"));
  const modes = h("div", { class: "modes", role: "group" });
  const choose = async (mode) => {
    $$(".mode", modes).forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.mode === mode)));
    body.replaceChildren(h("p", { class: "muted" }, "One moment…"));
    const content = mode === "book" ? await bookPanel(d.url, null, true) : mode === "article" ? articlePanel(d.url)
      : mode === "archive" ? archivePanel(d.url) : mode === "scan" ? scanPanel(d.url) : mirrorPanel(d.url);
    body.replaceChildren(content);
  };
  for (const key of d.options) {
    const [title, desc] = MODES[key];
    modes.append(h("button", { type: "button", class: "mode", dataset: { mode: key }, "aria-pressed": "false", onclick: () => choose(key) }, h("b", {}, title), h("span", {}, desc)));
  }
  panel.append(modes, body);
  if (d.suggested) setTimeout(() => choose(d.suggested), 0);
  return panel;
}

async function startAndShow(kind, params, title) {
  try {
    const job = await runJob(kind, params, title);
    toast(`Started: ${job.title}`);
    location.hash = "#/activity";
  } catch (e) { toast(e.message, true, 7000); }
}

async function bookPanel(url, kindline, inline = false) {
  const wrap = inline ? h("div", { class: "stack" }) : h("div", { class: "panel" }, kindline);
  wrap.append(h("p", { class: "muted" }, "Reading the contents page… If a “verify you are human” check appears in Chrome, complete it there."));
  let p;
  try { p = await api("/api/preview/book", { method: "POST", body: { url } }); }
  catch (e) { wrap.replaceChildren(...(kindline ? [kindline] : []), h("div", { class: "note bad" }, e.message)); return wrap; }
  const coverEl = p.cover_url ? h("img", { class: "cover", src: p.cover_url, alt: "", referrerpolicy: "no-referrer", onerror: (e) => e.target.replaceWith(h("div", { class: "spine" }, p.title)) }) : h("div", { class: "spine" }, p.title);
  const follow = p.mode === "follow";
  const start = numInput({ value: p.existing ? Math.min((p.existing.downloaded || 0) + 1, p.total) : 1, "aria-label": "From chapter" });
  const end = numInput({ placeholder: follow ? "until the end" : String(p.total), "aria-label": "To chapter" });
  const quick = (label, a, b) => h("button", { type: "button", class: "chip", onclick: () => { start.value = a; end.value = b ?? ""; } }, label);
  const formats = formatPicker(["epub"]);
  const followUp = followToggle("Check for new chapters every day and download them", !!p.existing?.follow_updates);
  const startBtn = h("button", { class: "btn gold", type: "button", onclick: () => startAndShow("book", {
    url: p.source_url, start: Number(start.value) || 1, end: Number(end.value) || null, formats: formats.lastChild.value(), follow_updates: followUp.value(),
  }, p.title) }, icon("down"), "Download");
  wrap.replaceChildren(...(kindline ? [kindline] : []),
    h("div", { class: "preview" }, coverEl, h("div", {},
      h("h3", {}, p.title),
      h("div", { class: "facts" }, p.author && h("span", {}, "by ", h("b", {}, p.author)), h("span", {}, h("b", {}, follow ? "Unknown length" : `${fmtNum(p.total)} chapters`)),
        p.existing && h("span", {}, h("b", {}, fmtNum(p.existing.downloaded)), " already in your library")),
      p.description && h("p", { class: "muted small" }, p.description.slice(0, 320)),
      h("p", { class: "small muted" }, p.notes),
      !follow && p.sample?.length ? h("ul", { class: "sample" }, p.sample.flatMap((r, i) => [
        i && r.n - p.sample[i - 1].n > 1 ? h("li", { "aria-hidden": "true" }, "…") : null,
        h("li", {}, `${r.n}. ${r.title || "Chapter " + r.n}`)])) : null)),
    h("div", { class: "options" },
      h("div", { class: "range" },
        h("label", { class: "field" }, h("span", {}, follow ? "Start at chapter" : "From chapter"), start),
        h("label", { class: "field" }, h("span", {}, follow ? "Stop after chapter" : "To chapter"), end),
        !follow && h("div", { class: "chips" }, quick("All", 1), quick("First 10", 1, Math.min(10, p.total)), quick("Latest 10", Math.max(1, p.total - 9), p.total))),
      formats, followUp,
      h("div", { class: "note calm" }, "Gleaner waits about 30 seconds between chapters so the site doesn't block you. You can close this page — downloads keep going while Gleaner is open."),
      h("div", { class: "row" }, startBtn)));
  return wrap;
}

function articlePanel(url) {
  const formats = formatPicker(["epub"]);
  return h("div", { class: "stack" }, h("p", { class: "muted" }, "Gleaner opens the page, keeps the article text and leaves out menus, ads and comments."),
    formats, h("div", { class: "row" }, h("button", { class: "btn gold", type: "button", onclick: () => startAndShow("articles", { url, formats: formats.lastChild.value() }) }, icon("down"), "Save article")));
}
function archivePanel(url) {
  const parts = h("div", { class: "chips" }, ...[["screenshot", "Full-page screenshot"], ["mhtml", "Single-file copy (.mhtml)"], ["pdf", "PDF"], ["text", "Readable text"]]
    .map(([k, l]) => h("button", { type: "button", class: "chip", "aria-pressed": "true", dataset: { k }, onclick: (e) => e.currentTarget.setAttribute("aria-pressed", String(e.currentTarget.getAttribute("aria-pressed") !== "true")) }, l)));
  return h("div", { class: "stack" }, h("p", { class: "muted" }, "Keeps the page exactly as it looks today — useful for receipts, posts and pages that might change or disappear."),
    h("div", { class: "field" }, h("span", {}, "Include"), parts),
    h("div", { class: "row" }, h("button", { class: "btn gold", type: "button", onclick: () => startAndShow("archive", { url, parts: $$("[aria-pressed=true]", parts).map((b) => b.dataset.k) }) }, icon("down"), "Save exact copy")));
}
function scanPanel(url) {
  const btn = h("button", { class: "btn gold", type: "button" }, icon("search"), "Find files");
  const status = h("p", { class: "muted" }, "Gleaner scrolls through the page and lists every image, document, audio and video file it links to. You choose what to save next.");
  btn.onclick = async () => {
    btn.disabled = true; status.textContent = "Scanning the page…";
    try {
      const job = await runJob("scan", { url });
      const done = await waitJob(job.id);
      if (done.status === "done" && done.item_id) location.hash = `#/library/${done.item_id}`;
      else { status.textContent = done.error || "The scan didn't finish."; btn.disabled = false; }
    } catch (e) { status.textContent = e.message; btn.disabled = false; }
  };
  return h("div", { class: "stack" }, status, h("div", { class: "note calm" }, "Streaming video (like YouTube) isn't a file and won't be listed — only files the page offers directly."), h("div", { class: "row" }, btn));
}
function mirrorPanel(url) {
  const pages = numInput({ value: 30, max: "1000", "aria-label": "Maximum pages" });
  const depth = numInput({ value: 3, max: "10", "aria-label": "Link depth" });
  const stay = followToggle("Only pages inside this section of the site", true);
  return h("div", { class: "stack" }, h("p", { class: "muted" }, "Saves each page as a single-file copy plus readable text, and builds one e-book of the whole section. Good for documentation and blogs."),
    h("div", { class: "range" }, h("label", { class: "field" }, h("span", {}, "Up to pages"), pages), h("label", { class: "field" }, h("span", {}, "Links deep"), depth)), stay,
    h("div", { class: "note calm" }, "Gleaner follows the site's robots.txt rules and waits between pages."),
    h("div", { class: "row" }, h("button", { class: "btn gold", type: "button", onclick: () => startAndShow("mirror", { url, max_pages: Number(pages.value) || 30, depth: Number(depth.value) || 3, stay_in_folder: stay.value() }) }, icon("down"), "Save site")));
}
function wikiPanel(d, kindline) {
  let depth = 1;
  const depthChips = h("div", { class: "chips" }, ...[[0, "Just this article"], [1, "Plus the articles it links to"], [2, "Two levels deep"]]
    .map(([v, l]) => h("button", { type: "button", class: "chip", "aria-pressed": String(v === depth), onclick: (e) => { depth = v; $$(".chip", depthChips).forEach((c) => c.setAttribute("aria-pressed", "false")); e.currentTarget.setAttribute("aria-pressed", "true"); } }, l)));
  const max = numInput({ value: 20, max: "500" });
  const per = numInput({ value: 10, max: "100" });
  const formats = formatPicker(["epub"]);
  return h("div", { class: "panel" }, kindline, h("h3", {}, "Make an offline Wikipedia book"),
    h("p", { class: "muted" }, "Uses Wikipedia's official API. The text is free to reuse — Gleaner adds the credit Wikipedia asks for."),
    h("div", { class: "options" }, h("div", { class: "field" }, h("span", {}, "How much"), depthChips),
      h("div", { class: "range" }, h("label", { class: "field" }, h("span", {}, "At most articles"), max), h("label", { class: "field" }, h("span", {}, "Links followed per article"), per)),
      formats,
      h("div", { class: "row" }, h("button", { class: "btn gold", type: "button", onclick: () => startAndShow("wiki", { url: d.url, depth, max_articles: Number(max.value) || 20, links_per_page: Number(per.value) || 10, formats: formats.lastChild.value() }) }, icon("down"), "Build book"))));
}
function feedPanel(d, kindline) {
  const count = h("select", {}, ...[5, 10, 20, 50].map((n) => h("option", { value: n, selected: n === 10 }, `${n} newest articles`)));
  const follow = followToggle("Make a new digest every day", false);
  const formats = formatPicker(["epub"]);
  return h("div", { class: "panel" }, kindline, h("h3", {}, "Turn this feed into a reading digest"),
    h("p", { class: "muted" }, "Each article becomes a chapter. When the feed already includes the full text, Gleaner doesn't even need to visit the site."),
    h("div", { class: "options" }, h("label", { class: "field" }, h("span", {}, "Include"), count), formats, follow,
      h("div", { class: "row" }, h("button", { class: "btn gold", type: "button", onclick: () => startAndShow("articles", { url: d.url, limit: Number(count.value), formats: formats.lastChild.value(), follow_updates: follow.value() }, d.title) }, icon("down"), "Make digest"))));
}
function podcastPanel(d, kindline) {
  const latest = h("select", {}, h("option", { value: "0" }, "Just add it to my library"), ...[1, 3, 5, 10].map((n) => h("option", { value: n, selected: n === 3 }, `Download the latest ${n}`)));
  const follow = followToggle("Download new episodes automatically", false);
  return h("div", { class: "panel" }, kindline, h("h3", {}, d.title),
    h("div", { class: "options" }, h("label", { class: "field" }, h("span", {}, "Episodes"), latest), follow,
      h("div", { class: "row" }, h("button", { class: "btn gold", type: "button", onclick: () => startAndShow("podcast", { url: d.url, latest: Number(latest.value), follow_updates: follow.value() }, d.title) }, icon("down"), "Subscribe"))));
}
function iaPanel(d, kindline) {
  const btn = h("button", { class: "btn gold", type: "button" }, "List its files");
  btn.onclick = async () => {
    btn.disabled = true;
    try { const job = await runJob("ia_item", { identifier: d.identifier }); const done = await waitJob(job.id); if (done.item_id) location.hash = `#/library/${done.item_id}`; else toast(done.error || "Couldn't open that item.", true); }
    catch (e) { toast(e.message, true); }
    btn.disabled = false;
  };
  return h("div", { class: "panel" }, kindline, h("p", { class: "muted" }, "Gleaner lists the item's files with their sizes, and you choose which to download. Each download keeps a note of its licence."), h("div", { class: "row" }, btn));
}
function filePanel(d, kindline) {
  return h("div", { class: "panel" }, kindline, h("p", { class: "muted" }, d.url),
    h("div", { class: "row" }, h("button", { class: "btn gold", type: "button", onclick: async () => {
      try { await api("/api/file", { method: "POST", body: { url: d.url } }); location.hash = "#/activity"; } catch (e) { toast(e.message, true); } } }, icon("down"), "Download file")));
}

// ------------------------------------------------------------------ Viewer (plays and opens results in place)
const SAVE_LABEL = { link: "Save to my list", ia_item: "Choose files to download", podcast: "Subscribe", wiki: "Save as book",
  article: "Save article", commons: "Download", file: "Download", peertube: "Download or save" };
const SOURCE_LABEL = { youtube: "YouTube", peertube: "PeerTube", dailymotion: "Dailymotion", archive: "Internet Archive", podcasts: "Podcast",
  radio: "Live radio", openverse: "Openverse", wikipedia: "Wikipedia", gutenberg: "Project Gutenberg", news: "News", commons: "Wikimedia Commons",
  tiktok: "TikTok", vimeo: "Vimeo", spotify: "Spotify", soundcloud: "SoundCloud", instagram: "Instagram", x: "X", twitch: "Twitch" };
async function saveResult(r) {
  try {
    const res = await api("/api/discover/save", { method: "POST", body: r });
    toast(res.message || "Saved.");
    if (res.job) { store.jobs.set(res.job.id, res.job); refreshChrome(); }
    if (res.open_item_when_done && res.job) { const done = await waitJob(res.job.id); if (done.item_id) location.hash = `#/library/${done.item_id}`; }
  } catch (e) { toast(e.message, true, 7000); }
}
function closeViewer() {
  const v = $("#viewer");
  if (!v || v.hidden) return;
  v.hidden = true; v.replaceChildren();
  document.body.style.overflow = "";
}
async function openViewer(r) {
  const v = $("#viewer");
  const stage = h("div", { class: "stage" });
  const body = h("div", { class: "sheet-body" });
  const play = r.play || {};
  const sourceName = SOURCE_LABEL[r.source] || r.provider || r.source;
  const actions = h("div", { class: "actions", style: { marginTop: "4px" } },
    r.save && h("button", { class: "btn gold", type: "button", onclick: (e) => { e.currentTarget.disabled = true; saveResult(r); } }, r.save.action === "link" ? null : icon("down"), SAVE_LABEL[r.save.action] || "Save"),
    r.page && /^https?:/.test(r.page) && h("a", { class: "btn ghost", href: r.page, target: "_blank", rel: "noopener" }, r.source === "podcasts" ? "Open the feed" : r.source === "news" ? "Open the original" : `Open on ${sourceName}`));
  v.replaceChildren(h("div", { class: "sheet" },
    h("div", { class: "sheet-head" }, h("div", { style: { minWidth: 0 } }, h("h2", {}, r.title || "Untitled"),
      h("div", { class: "who" }, [r.creator, sourceName, r.duration, r.date].filter(Boolean).join(" · "), r.license ? h("span", { style: { color: "var(--field)", fontWeight: 600 } }, ` · ${r.license}`) : null)),
      h("button", { class: "x", type: "button", onclick: closeViewer, "aria-label": "Close" }, "Close")),
    stage, body));
  v.hidden = false;
  document.body.style.overflow = "hidden";
  v.onclick = (e) => { if (e.target === v) closeViewer(); };
  body.append(actions);
  if (r.description) body.append(h("p", { class: "desc" }, r.description));
  if (play.type === "iframe") {
    const ratio = play.ratio || "16/9";
    if (ratio === "9/16") stage.classList.add("portrait");
    const frame = h("iframe", { src: play.src, title: r.title || "Player", allow: "autoplay; encrypted-media; fullscreen; picture-in-picture; clipboard-write", allowfullscreen: true,
      referrerpolicy: "strict-origin-when-cross-origin", style: ratio === "audio" ? { height: "352px" } : { aspectRatio: ratio, maxHeight: "78vh" } });
    stage.append(frame);
  } else if (play.type === "video") stage.append(h("video", { src: play.src, controls: true, autoplay: true, style: { maxHeight: "78vh" } }));
  else if (play.type === "audio") stage.append(h("div", { style: { width: "100%", padding: "10px 0" } }, h("audio", { src: play.src, controls: true, autoplay: true }),
      play.live ? h("p", { style: { color: "#A9AECB", textAlign: "center", margin: "0 0 18px", fontSize: "14px" } }, "Live stream — plays while this window is open.") : null));
  else if (play.type === "image") stage.append(h("img", { src: play.src, alt: r.title || "", referrerpolicy: "no-referrer" }));
  else if (play.type === "read") {
    stage.style.background = "var(--card)";
    const view = h("article", { class: "readview" }, h("p", { class: "muted" }, play.read.type === "web" ? "Opening the article in Chrome and pulling out the text…" : "Loading…"));
    stage.append(view);
    const q = new URLSearchParams(play.read).toString();
    try {
      const doc = await api(`/api/discover/read?${q}`);
      view.replaceChildren(...[play.read.type === "web" ? null : h("h1", { style: { fontSize: "1.6em", marginBottom: ".8em" } }, doc.title), h("div", { html: doc.html }),
        h("p", { class: "muted small", style: { marginTop: "2em" } }, doc.credit || "", " ", h("a", { href: doc.source, target: "_blank", rel: "noopener" }, "Source"))].filter(Boolean));
    } catch (e) { view.replaceChildren(h("div", { class: "note bad" }, e.message)); }
  } else if (play.type === "podcast") {
    stage.style.background = "var(--card)";
    const player = h("audio", { controls: true, style: { width: "100%", margin: "16px 0" } });
    const list = h("ul", { class: "episodes" }, h("li", {}, h("span", { class: "muted" }, "Loading episodes…")));
    stage.append(h("div", { style: { width: "100%", padding: "0 22px" } }, player, list));
    try {
      const feed = await api(`/api/discover/podcast?feed=${encodeURIComponent(play.src)}`);
      list.replaceChildren(...feed.episodes.map((ep) => {
        const li = h("li", {}, h("button", { class: "btn small ghost", type: "button", "aria-label": `Play ${ep.title}`, onclick: () => {
          player.src = ep.url; player.play(); $$("li", list).forEach((x) => x.classList.remove("on")); li.classList.add("on"); } }, icon("play")),
          h("div", { class: "t" }, h("b", {}, ep.title), h("small", {}, [ep.published && new Date(ep.timestamp * 1000).toLocaleDateString(), ep.duration].filter(Boolean).join(" · "))));
        return li;
      }));
      if (!feed.episodes.length) list.replaceChildren(h("li", {}, "This feed has no episodes."));
    } catch (e) { list.replaceChildren(h("li", { class: "note bad" }, e.message)); }
  }
}
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("#viewer").hidden) closeViewer(); });

// ------------------------------------------------------------------ Discover
const GROUPS = [["all", "Everything"], ["watch", "Watch"], ["listen", "Listen"], ["read", "Read"], ["look", "Look"]];
function resultCard(r) {
  const label = SOURCE_LABEL[r.source] || r.source;
  const ph = h("div", { class: `ph k-${r.kind}` }, r.title);
  const thumb = r.thumb ? h("img", { src: r.thumb, alt: "", loading: "lazy", referrerpolicy: "no-referrer", onerror: (e) => e.target.replaceWith(ph) }) : ph;
  return h("button", { class: "dcard", type: "button", onclick: () => openViewer(r), title: r.title },
    h("div", { class: "th" }, thumb, r.play?.live ? h("span", { class: "badge2 live" }, "LIVE") : r.duration ? h("span", { class: "badge2" }, r.duration) : null),
    h("strong", {}, r.title),
    h("small", {}, [r.creator || label, r.date].filter(Boolean).join(" · ")),
    r.license ? h("small", { class: "lic" }, r.license) : null);
}
routes.discover = async (parts, query) => {
  const sources = (await api("/api/discover/sources")).sources.filter((s) => s.enabled);
  let group = query.get("tab") || "all";
  let lastQ = "";
  const input = h("input", { type: "search", placeholder: "Search videos, music, podcasts, radio, books, news… or paste a link", "aria-label": "Search", autocomplete: "off" });
  const tabs = h("div", { class: "tabs", role: "tablist", style: { marginTop: "26px" } });
  const out = h("div");
  const drawTabs = () => tabs.replaceChildren(...GROUPS.map(([k, l]) => h("button", { role: "tab", "aria-selected": String(k === group), onclick: () => { group = k; drawTabs(); run(lastQ); } }, l)));
  const intro = () => h("div", { class: "guide", style: { marginTop: "30px", borderTop: 0, paddingTop: 0 } },
    sources.map((s) => h("div", {}, h("b", {}, s.label), h("span", {}, s.needs_key ? "Add a free API key in Settings to include it." : s.note))));
  let runId = 0;
  async function run(q) {
    q = (q || "").trim();
    lastQ = q;
    const id = ++runId;
    if (!q) { out.replaceChildren(intro()); return; }
    if (/^(https?:\/\/|www\.)\S+$/i.test(q)) {
      try { const card = await api("/api/discover/embed", { method: "POST", body: { url: q } }); openViewer(card); }
      catch (e) { location.hash = `#/collect?url=${encodeURIComponent(q)}`; }
      return;
    }
    history.replaceState(null, "", `#/discover?q=${encodeURIComponent(q)}`);
    const chosen = sources.filter((s) => group === "all" || s.group === group);
    out.replaceChildren(...chosen.map((s) => {
      const grid = h("div", { class: "cards" }, ...Array.from({ length: 6 }, () => h("div", { class: "skeleton" })));
      const more = h("button", { class: "btn small ghost", type: "button", hidden: true }, "Show all");
      const sec = h("section", { class: "src" }, h("div", { class: "src-head" }, h("h2", {}, s.label), h("span", {}, s.note), more), grid);
      (async () => {
        try {
          const res = await api(`/api/discover/search?source=${s.id}&q=${encodeURIComponent(q)}`);
          if (id !== runId) return;
          if (res.needs_key) { grid.replaceChildren(h("p", { class: "quiet" }, res.needs_key, " ", h("a", { href: "#/settings" }, "Open Settings"))); return; }
          if (!res.results.length) { sec.remove(); return; }
          const limit = group === "all" ? 12 : 24;
          if (group === "all") grid.classList.add("strip");
          const draw = (n) => grid.replaceChildren(...res.results.slice(0, n).map(resultCard));
          draw(limit);
          if (res.results.length > limit || group === "all") {
            more.hidden = false; more.textContent = group === "all" ? `More from ${s.label}` : `Show all ${res.results.length}`;
            more.onclick = () => { if (group === "all") { group = s.group; drawTabs(); run(lastQ); } else { draw(999); more.hidden = true; } };
          }
        } catch (e) {
          if (id === runId) grid.replaceChildren(h("p", { class: "quiet" }, e.message));
        }
      })();
      return sec;
    }));
  }
  let timer;
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") { clearTimeout(timer); run(input.value); } });
  input.addEventListener("input", () => { clearTimeout(timer); if (!/^https?:/i.test(input.value)) timer = setTimeout(() => run(input.value), 700); });
  drawTabs();
  const el = h("div", { class: "page wide" },
    h("h1", {}, "Discover"),
    h("p", { class: "lede" }, "One search across open video, music, podcasts, live radio, books, news and Wikipedia. Everything plays or opens right here — and you can keep what you like."),
    h("div", { class: "linkbar" }, input, h("button", { class: "btn gold", type: "button", onclick: () => run(input.value) }, "Search")),
    h("p", { class: "small muted", style: { marginTop: "10px" } }, "Got a link from YouTube, TikTok, Instagram, X, Spotify, SoundCloud, Vimeo or Twitch? Paste it to play it here."),
    tabs, out);
  const q = query.get("q");
  if (q) { input.value = q; run(q); } else out.replaceChildren(intro());
  setTimeout(() => input.focus(), 50);
  return { el };
};

// ------------------------------------------------------------------ Create (creator research → production brief)
const COUNTRY_CODES = "AE AR AT AU BD BE BG BO BR CA CH CL CM CN CO CR CZ DE DK DO DZ EC EE EG ES ET FI FR GB GH GR GT HK HN HR HU ID IE IL IN IQ IR IS IT JM JO JP KE KH KR KW KZ LB LK LT LU LV MA MX MY NG NI NL NO NP NZ OM PA PE PH PK PL PR PT PY QA RO RS RU RW SA SE SG SI SK SN SV TH TN TR TW TZ UA UG US UY UZ VE VN ZA ZM ZW".split(" ");
const regionName = (() => { try { const d = new Intl.DisplayNames(["en"], { type: "region" }); return (c) => d.of(c) || c; } catch (e) { return (c) => c; } })();
const PLATFORM_LABEL = { tiktok: "TikTok", shorts: "YouTube Shorts", reels: "Instagram Reels", youtube: "YouTube video", x: "X video", podcast: "Podcast" };
const PRODUCTION_LABEL = { phone: "Filming on a phone", ai: "AI-generated video", voiceover: "Voice-over with visuals", talking: "Talking to camera" };
const AUDIENCES = ["Students", "Young professionals", "Parents", "Small business owners", "Gamers", "Football fans", "Fitness beginners", "Foodies"];
function chipGroup(options, value, onchange) {
  const box = h("div", { class: "chips", role: "group" });
  const draw = (v) => box.replaceChildren(...Object.entries(options).map(([k, l]) => h("button", { type: "button", class: "chip", "aria-pressed": String(k === v), onclick: () => { draw(k); onchange(k); } }, l)));
  draw(value);
  return box;
}
function sparkline(series) {
  if (!series?.length) return h("div");
  const max = Math.max(...series.map((p) => p.views), 1), w = 300, hgt = 56;
  const pts = series.map((p, i) => `${(i / Math.max(series.length - 1, 1)) * w},${hgt - 4 - (p.views / max) * (hgt - 8)}`).join(" ");
  const el = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  el.setAttribute("viewBox", `0 0 ${w} ${hgt}`); el.setAttribute("preserveAspectRatio", "none"); el.setAttribute("role", "img");
  el.setAttribute("aria-label", `Daily Wikipedia views over ${series.length} days`);
  el.innerHTML = `<polyline points="${pts}" fill="none" stroke="#B58A1E" stroke-width="2" vector-effect="non-scaling-stroke"/>`;
  return el;
}
const fmtMetric = (e) => e.metric == null ? "" : e.metric_label === "chart position" ? `#${e.metric}` : `${fmtNum(e.metric)} ${e.metric_label}`;
routes.create = async (parts, query) => {
  const st = store.state || await api("/api/state");
  const defaultCountry = (navigator.language.split("-")[1] || "US").toUpperCase();
  const prefs = store_get("create", { audience: "", country: COUNTRY_CODES.includes(defaultCountry) ? defaultCountry : "US", platform: "tiktok", production: "phone", language: "English" });
  const savePrefs = () => store_set("create", prefs);
  let research = null, angle = null, selected = new Set();
  const audience = h("input", { type: "text", value: prefs.audience, placeholder: "Who is it for? e.g. university students in Accra", "aria-label": "Audience", oninput: (e) => { prefs.audience = e.target.value; savePrefs(); } });
  const country = h("select", { "aria-label": "Country", onchange: (e) => { prefs.country = e.target.value; savePrefs(); } },
    COUNTRY_CODES.map((c) => [c, regionName(c)]).sort((a, b) => a[1].localeCompare(b[1])).map(([c, n]) => h("option", { value: c, selected: c === prefs.country }, n)));
  const topic = h("input", { type: "search", placeholder: "Topic (optional) — leave empty to see what people there are looking at today", "aria-label": "Topic", value: query.get("topic") || "" });
  const step2 = h("section", { class: "step dim" }, h("header", {}, h("b", {}, "2"), h("h2", {}, "Look at the evidence"), h("span", {}, "Dated examples with links, so you can check them.")), h("p", { class: "muted" }, "Your results appear here."));
  const step3 = h("section", { class: "step dim" }, h("header", {}, h("b", {}, "3"), h("h2", {}, "Get a production brief"), h("span", {}, "Hook, script, shot list and caption.")), h("p", { class: "muted" }, "Pick a topic and an angle first."));
  const go = h("button", { class: "btn gold", type: "button", onclick: () => run() }, "Find ideas");
  topic.addEventListener("keydown", (e) => { if (e.key === "Enter") run(); });

  async function run() {
    const t = topic.value.trim();
    step2.classList.remove("dim");
    const body = h("div", {}, h("p", { class: "muted" }, t ? `Checking Wikipedia, YouTube, news and podcasts for “${t}”…` : `Checking what people in ${regionName(prefs.country)} are reading, watching and listening to…`));
    step2.replaceChildren(step2.firstChild, body);
    try {
      if (!t) {
        const sig = await api(`/api/ideas/signals?country=${prefs.country}`);
        const item = (sec, e, i) => h("li", {}, h("span", { class: "rank" }, i + 1),
          h("div", {}, h("a", { href: e.url, target: "_blank", rel: "noopener" }, e.title), h("small", {}, [fmtMetric(e), e.date, e.detail].filter(Boolean).join(" · "))),
          h("button", { class: "btn small ghost", type: "button", onclick: () => { topic.value = sec.id === "youtube" ? e.title.split(/[|\-–(]/)[0].trim() : e.title; run(); } }, "Research"));
        const column = (sec) => h("div", {}, h("h3", {}, sec.label),
          sec.error
            ? h("p", { class: "muted small" }, sec.error, sec.error.includes("Settings") ? [" ", h("a", { href: "#/settings" }, "Open Settings")] : null)
            : h("ol", { class: "evlist" }, sec.items.slice(0, 12).map((e, i) => item(sec, e, i))));
        body.replaceChildren(
          h("p", { class: "muted small" }, `What people in ${regionName(prefs.country)} are paying attention to (checked ${sig.checked.replace("T", " ")}). Pick anything to research it.`),
          h("div", { class: "sig" }, sig.sections.map(column)));
        return;
      }
      research = await api(`/api/ideas/topic?topic=${encodeURIComponent(t)}&country=${prefs.country}&country_name=${encodeURIComponent(regionName(prefs.country))}&lang=en`);
      drawEvidence(body);
      drawBriefStep();
    } catch (e) { body.replaceChildren(h("div", { class: "note bad" }, e.message)); }
  }

  function drawEvidence(body) {
    const r = research;
    selected = new Set();
    const m = r.momentum;
    const mom = m ? h("div", { class: "momentum" },
      h("div", {}, h("div", { class: "big " + (m.change > 0 ? "up" : m.change < 0 ? "down" : "") }, m.change == null ? "—" : `${m.change > 0 ? "+" : ""}${m.change}%`),
        h("div", { class: "small muted" }, "Wikipedia interest, last 7 days vs the 7 before")),
      h("div", {}, sparkline(m.series), h("div", { class: "small muted" }, h("a", { href: m.url, target: "_blank", rel: "noopener" }, m.article), ` — ${fmtNum(m.last7)} views this week. ${m.description || ""}`)))
      : h("p", { class: "muted small" }, "No matching Wikipedia article, so there's no interest trend for this topic.");
    const lists = h("div", { class: "sig" }, r.sections.map((sec) => h("div", {}, h("h3", {}, sec.label),
      sec.error ? h("p", { class: "muted small" }, sec.error) : !sec.items.length ? h("p", { class: "muted small" }, "Nothing found.") :
      h("ul", { class: "evlist" }, sec.items.slice(0, 8).map((e, i) => {
        const id = e.url; if (i < 3) selected.add(id);
        const box = h("input", { type: "checkbox", checked: i < 3, "aria-label": "Use as evidence in the brief", onchange: (ev) => { ev.target.checked ? selected.add(id) : selected.delete(id); } });
        return h("li", {}, box, h("div", {}, h("a", { href: e.url, target: "_blank", rel: "noopener" }, e.title), h("small", {}, [e.detail, e.date, fmtMetric(e)].filter(Boolean).join(" · "))), h("span"));
      })))));
    angle = r.angles[0]?.title || r.topic;
    const angleBox = h("div", { class: "angles", role: "group" });
    const custom = h("input", { type: "text", placeholder: "Or write your own angle", "aria-label": "Your own angle", oninput: (e) => { if (e.target.value.trim()) { angle = e.target.value.trim(); $$(".angle", angleBox).forEach((b) => b.setAttribute("aria-pressed", "false")); } } });
    angleBox.append(...r.angles.map((a, i) => h("button", { type: "button", class: "angle", "aria-pressed": String(i === 0), onclick: (ev) => { angle = a.title; custom.value = ""; $$(".angle", angleBox).forEach((b) => b.setAttribute("aria-pressed", "false")); ev.currentTarget.setAttribute("aria-pressed", "true"); } },
      h("b", {}, a.title), h("span", {}, a.why))));
    body.replaceChildren(h("p", { class: "muted small" }, `Checked ${r.checked.replace("T", " ")}. Ticked items go into your brief as sources.`), mom, lists,
      h("h3", { style: { margin: "26px 0 6px" } }, "Choose an angle"), angleBox, h("div", { style: { marginTop: "10px" } }, custom));
  }

  function drawBriefStep() {
    step3.classList.remove("dim");
    const out = h("div");
    const lang = h("input", { type: "text", value: prefs.language, "aria-label": "Language of the script", style: { maxWidth: "200px" }, oninput: (e) => { prefs.language = e.target.value; savePrefs(); } });
    const writer = st.settings.llm_provider && st.settings.llm_provider !== "none" ? `Written by your AI writer (${st.settings.llm_provider}).` : "Written with built-in templates. Add an AI writer in Settings for better scripts.";
    const btn = h("button", { class: "btn gold", type: "button", onclick: async () => {
      btn.disabled = true; out.replaceChildren(h("p", { class: "muted" }, "Writing your brief…"));
      const evidence = research.sections.flatMap((s) => s.items).filter((e) => selected.has(e.url));
      if (research.momentum) evidence.unshift({ title: `Wikipedia: ${research.momentum.article} (${research.momentum.last7} views in the last 7 days)`, url: research.momentum.url, source: "wikipedia", date: research.momentum.series.at(-1)?.date });
      try {
        const brief = await api("/api/ideas/brief", { method: "POST", body: { topic: research.topic, angle, audience: prefs.audience, country_name: regionName(prefs.country),
          platform: prefs.platform, production: prefs.production, language: prefs.language, evidence } });
        out.replaceChildren(briefView(brief));
      } catch (e) { out.replaceChildren(h("div", { class: "note bad" }, e.message)); }
      btn.disabled = false; btn.textContent = "Write it again";
    } }, "Write the brief");
    step3.replaceChildren(step3.firstChild,
      h("div", { class: "stack" },
        h("div", { class: "field" }, h("span", {}, "How will you make it?"), chipGroup(PRODUCTION_LABEL, prefs.production, (v) => { prefs.production = v; savePrefs(); })),
        h("label", { class: "field" }, h("span", {}, "Script language"), lang),
        h("div", { class: "row" }, btn, h("span", { class: "muted small" }, writer))), out);
  }

  function briefView(b) {
    const text = () => [b.title, `${b.platform} — ${b.format}`, "", "HOOKS", ...b.hooks.map((x, i) => `${i + 1}. ${x}`), "", "OUTLINE", ...b.outline.map((o) => `${o.time} ${o.beat}: ${o.content}`),
      "", "SCRIPT", ...b.script, "", "SHOTS", ...b.shots.map((s) => `${s.shot}: ${s.what} — ${s.how}`), "", "CAPTION", b.caption, b.hashtags.join(" "), "", "SOURCES", ...b.sources.map((s) => `${s.title} (${s.date || "undated"}) ${s.url}`)].join("\n");
    return h("div", { class: "brief" },
      b.warning ? h("div", { class: "note" }, b.warning) : null,
      h("h2", { style: { fontSize: "26px", marginTop: 0 } }, b.title),
      h("p", { class: "muted" }, `${b.platform} · ${b.format} · ${b.production} · for ${b.audience}`),
      h("div", { class: "actions" },
        h("button", { class: "btn gold", type: "button", onclick: async (e) => { e.currentTarget.disabled = true; const r = await api("/api/ideas/save", { method: "POST", body: { brief: b } }); toast("Saved to your library."); location.hash = `#/library/${r.item_id}`; } }, "Save to library"),
        h("button", { class: "btn ghost", type: "button", onclick: async () => { try { await navigator.clipboard.writeText(text()); toast("Copied."); } catch (e) { toast("Couldn't copy — select the text instead.", true); } } }, "Copy as text")),
      h("h2", {}, "Hook options"), h("ol", {}, b.hooks.map((x) => h("li", {}, x))),
      h("h2", {}, "Outline"), h("table", {}, h("tr", {}, h("th", {}, "Time"), h("th", {}, "Beat"), h("th", {}, "What happens")), b.outline.map((o) => h("tr", {}, h("td", {}, o.time), h("td", {}, o.beat), h("td", {}, o.content)))),
      h("h2", {}, b.script_is_draft ? "Talking points" : "Script"),
      b.script_is_draft ? h("p", { class: "muted small" }, "Say these in your own words. For a full written script, add an AI writer in ", h("a", { href: "#/settings" }, "Settings"), ".") : null,
      b.script.map((x) => h("p", {}, x)),
      h("h2", {}, "Shot list"), h("ol", {}, b.shots.map((s) => h("li", {}, h("b", {}, s.what), h("br"), h("span", { class: "muted" }, s.how)))),
      h("h2", {}, "On-screen text"), h("ul", {}, b.on_screen_text.map((x) => h("li", {}, x))),
      h("h2", {}, "Caption"), h("p", {}, b.caption), h("p", { class: "muted" }, b.hashtags.join(" ")),
      h("h2", {}, "Notes"), h("p", {}, b.platform_notes), h("p", {}, b.production_notes),
      h("h2", {}, "Before you post"), h("ul", {}, b.checklist.map((x) => h("li", {}, x))),
      h("h2", {}, "Sources"), b.sources.length ? h("ol", {}, b.sources.map((s) => h("li", {}, h("a", { href: s.url, target: "_blank", rel: "noopener" }, s.title), h("span", { class: "muted small" }, ` — ${s.source} ${s.date || ""}`)))) : h("p", { class: "muted" }, "No sources selected."));
  }

  const el = h("div", { class: "page wide" },
    h("h1", {}, "Create"),
    h("p", { class: "lede" }, "Find what your audience cares about, check the evidence behind it, and leave with a brief you can film, record or generate."),
    h("div", { class: "steps-row" },
      h("section", { class: "step" }, h("header", {}, h("b", {}, "1"), h("h2", {}, "Who and where"), h("span", {}, "Your audience, country and platform.")),
        h("div", { class: "stack" },
          h("div", { class: "grid2" }, h("label", { class: "field" }, h("span", {}, "Audience"), audience), h("label", { class: "field" }, h("span", {}, "Country"), country)),
          h("div", { class: "chips" }, AUDIENCES.map((a) => h("button", { type: "button", class: "chip", onclick: () => { audience.value = a; prefs.audience = a; savePrefs(); } }, a))),
          h("div", { class: "field" }, h("span", {}, "Platform"), chipGroup(PLATFORM_LABEL, prefs.platform, (v) => { prefs.platform = v; savePrefs(); })),
          h("div", { class: "linkbar", style: { marginTop: "6px" } }, topic, go))),
      step2, step3));
  if (topic.value) setTimeout(run, 0);
  return { el };
};

// ------------------------------------------------------------------ Activity
function jobCard(job) {
  const active = ["queued", "running", "challenge"].includes(job.status);
  const stateLabel = { queued: "Waiting", running: "Working", challenge: "Needs you", done: "Done", failed: "Failed", cancelled: "Stopped" }[job.status];
  const progress = job.total ? `${fmtNum(job.done)} of ${fmtNum(job.total)}${job.failed ? ` · ${job.failed} failed` : ""}` : "";
  const status = job.challenge ? h("div", { class: "note" }, `Complete the check in Chrome: ${job.challenge}`)
    : job.countdown_until ? h("div", { class: "countdown meta", dataset: { until: job.countdown_until, from: job.now } }, h("span", { class: "ring" }), h("span", { class: "cd-text" }, ""), h("span", {}, job.countdown_label))
    : job.status_text && active ? h("div", { class: "meta" }, job.status_text) : null;
  const card = h("article", { class: "job" + (job.status === "challenge" ? " challenge" : ""), id: "job-" + job.id },
    h("header", {}, h("div", {}, h("h3", {}, job.title), h("div", { class: "meta" }, JOBKIND[job.kind] || job.kind, job.started ? ` · started ${timeAgo(job.started)}` : "", progress ? ` · ${progress}` : "")),
      h("div", { class: "row" }, h("span", { class: "state " + job.status }, stateLabel),
        active && h("button", { class: "btn small ghost", type: "button", onclick: async () => { await api(`/api/jobs/${job.id}/cancel`, { method: "POST" }); } }, icon("stop"), "Stop"),
        job.item_id && h("a", { class: "btn small ghost", href: `#/library/${job.item_id}` }, "Open"))),
    stalks(job), status,
    !active && (job.result || job.error) ? h("div", { class: "meta" }, job.error || job.result) : null,
    job.log?.length ? h("details", { open: active && job.log.some((l) => l.level === "error") ? true : null }, h("summary", {}, "Details"),
      h("div", { class: "log" }, job.log.slice(-40).map((l) => h("div", { class: l.level }, l.text)))) : null);
  return card;
}
setInterval(() => {
  for (const el of $$(".countdown[data-until]")) {
    const until = Number(el.dataset.until), skew = Number(el.dataset.from) - Date.now() / 1000;
    const left = until - (Date.now() / 1000 + skew);
    const total = Number(el.dataset.total || (el.dataset.total = Math.max(left, 1)));
    $(".cd-text", el).textContent = left > 0 ? `${fmtDuration(left)} —` : "";
    $(".ring", el).style.setProperty("--p", `${Math.min(100, 100 - (left / total) * 100)}%`);
  }
}, 250);

routes.activity = async () => {
  const list = h("div", { class: "jobs" });
  const draw = () => {
    const jobs = [...store.jobs.values()].sort((a, b) => b.created - a.created);
    if (!jobs.length) list.replaceChildren(h("div", { class: "empty" }, h("h3", {}, "Nothing is running"), h("p", {}, "Downloads you start appear here with live progress."), h("a", { class: "btn gold", href: "#/collect" }, "Collect something")));
    else list.replaceChildren(...jobs.map(jobCard));
  };
  const el = h("div", { class: "page" }, h("div", { class: "spread" }, h("h1", {}, "Activity"),
    h("button", { class: "btn ghost", type: "button", onclick: () => { for (const [id, j] of store.jobs) if (["done", "failed", "cancelled"].includes(j.status)) store.jobs.delete(id); draw(); } }, "Clear finished")),
    h("p", { class: "lede" }, "Each stalk is one chapter, page or file. It turns gold when it's saved."), list);
  draw();
  return {
    el, onJobs: (job) => {
      if (!job) return draw();
      const old = $("#job-" + job.id);
      const openDetails = old && $("details", old)?.open;
      const fresh = jobCard(job);
      if (openDetails && $("details", fresh)) $("details", fresh).open = true;
      if (old) old.replaceWith(fresh); else draw();
    },
  };
};

// ------------------------------------------------------------------ Library
function coverFor(it, cls = "") {
  const spine = h("div", { class: `spine k-${it.kind} ${cls}` }, it.title);
  if (!it.cover_url) return spine;
  return h("img", { class: "cover " + cls, src: it.cover_url, alt: "", loading: "lazy", onerror: (e) => e.target.replaceWith(spine) });
}
const plural = (n, word) => `${fmtNum(n)} ${word}${n === 1 ? "" : "s"}`;
function progressText(it) {
  if (it.kind === "links") return plural(it.total, "item");
  if (TEXT_KINDS.has(it.kind)) {
    const unit = it.kind === "book" ? "chapter" : it.kind === "mirror" ? "page" : "article";
    return it.total && it.total > it.downloaded ? `${fmtNum(it.downloaded)} of ${plural(it.total, unit)}` : plural(it.downloaded, unit);
  }
  const what = it.kind === "podcast" ? "episode" : "file";
  return (it.total > it.downloaded ? `${fmtNum(it.downloaded)} of ${plural(it.total, what)}` : plural(it.total, what)) + (it.bytes ? " · " + fmtBytes(it.bytes) : "");
}
routes.library = async () => {
  let filter = store_get("lib-filter", "all");
  const data = await api("/api/items");
  store.items = data;
  const shelf = h("div");
  const results = h("div", { class: "results" });
  const search = h("input", { type: "search", placeholder: "Search inside everything you've saved", "aria-label": "Search library" });
  const kinds = ["all", ...new Set(data.items.map((i) => i.kind))];
  const chips = h("div", { class: "chips" });
  const drawChips = () => chips.replaceChildren(...kinds.map((k) => h("button", { type: "button", class: "chip", "aria-pressed": String(k === filter), onclick: () => { filter = k; store_set("lib-filter", k); drawChips(); drawShelf(); } }, k === "all" ? "Everything" : KIND[k] || k)));
  const drawShelf = () => {
    const items = (store.items?.items || []).filter((i) => filter === "all" || i.kind === filter);
    if (!items.length) { shelf.replaceChildren(h("div", { class: "empty" }, h("h3", {}, "Your library is empty"), h("p", {}, "Everything you collect lands here — books, articles, podcasts, files and page copies."), h("a", { class: "btn gold", href: "#/collect" }, "Collect something"))); return; }
    shelf.replaceChildren(h("div", { class: "shelf" }, items.map((it) => h("button", { class: "book", type: "button", onclick: () => { location.hash = `#/library/${it.id}`; } },
      coverFor(it), h("strong", {}, it.title),
      it.kind === "book" && it.total ? h("div", { class: "bar" }, h("i", { style: { width: `${Math.min(100, (it.downloaded / it.total) * 100)}%` } })) : null,
      h("small", {}, KIND[it.kind], " · ", progressText(it)),
      it.new_available ? h("small", { class: "new" }, `${it.new_available} new`) : null))));
  };
  let timer;
  search.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const q = search.value.trim();
      if (q.length < 2) { results.replaceChildren(); shelf.hidden = false; return; }
      const r = await api(`/api/search?q=${encodeURIComponent(q)}`);
      shelf.hidden = true;
      const re = new RegExp(q.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "ig");
      results.replaceChildren(h("p", { class: "muted small" }, r.results.length ? `${r.results.length} chapters mention “${q}”` : `Nothing mentions “${q}”.`),
        ...r.results.map((x) => h("button", { class: "hit", type: "button", onclick: () => { location.hash = `#/read/${x.item_id}/${x.n}`; } },
          h("strong", {}, x.item_title), h("span", { class: "muted small" }, ` — ${x.title || "Chapter " + x.n}`),
          h("div", { class: "small", html: x.snippet.replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c])).replace(re, (m) => `<mark>${m}</mark>`) }))));
    }, 300);
  });
  const s = data.stats;
  const el = h("div", { class: "page wide" },
    h("div", { class: "spread" }, h("h1", {}, "Library"), h("div", { class: "row" },
      h("button", { class: "btn ghost", type: "button", onclick: async () => { await runJob("check", { item_ids: (store.items?.items || []).filter((i) => i.follow_updates).map((i) => i.id), download: true }, "Check followed items"); toast("Checking followed items for new content…"); } }, icon("refresh"), "Check for new"),
      h("button", { class: "btn ghost", type: "button", onclick: () => api("/api/library/open", { method: "POST" }) }, icon("folder"), "Open folder"))),
    h("div", { class: "stats" }, h("div", {}, h("b", {}, fmtNum(s.items)), "items"), h("div", {}, h("b", {}, fmtNum(s.chapters)), "chapters & articles"),
      h("div", {}, h("b", {}, fmtNum(s.words)), "words"), h("div", {}, h("b", {}, s.words / 250 >= 90 ? `${Math.round(s.words / 250 / 60)} h` : `${Math.max(0, Math.round(s.words / 250))} min`), "of reading"), h("div", {}, h("b", {}, fmtBytes(s.bytes)), "of files")),
    h("div", { class: "toolbar" }, search, chips), results, shelf);
  drawChips(); drawShelf();
  return { el, onLibrary: async () => { store.items = await api("/api/items"); drawShelf(); } };
};

// ------------------------------------------------------------------ Item page
routes.item = async (parts) => {
  const id = parts[1];
  const el = h("div", { class: "page wide" });
  let tab = store_get("item-tab:" + id, null);
  async function draw() {
    let it;
    try { it = await api(`/api/items/${id}`); } catch (e) { el.replaceChildren(h("div", { class: "empty" }, h("h3", {}, "This item isn't in your library any more"), h("a", { class: "btn", href: "#/library" }, "Back to library"))); return; }
    const isText = TEXT_KINDS.has(it.kind);
    const title = h("h1", { class: "editable", title: "Click to rename", tabindex: "0" }, it.title);
    const rename = () => {
      const input = h("input", { type: "text", value: it.title, "aria-label": "Title", style: { fontSize: "26px", fontFamily: "var(--serif)" } });
      title.replaceWith(input); input.focus(); input.select();
      const done = async (save) => { if (save && input.value.trim() && input.value !== it.title) await api(`/api/items/${id}`, { method: "PATCH", body: { title: input.value } }); draw(); };
      input.addEventListener("keydown", (e) => { if (e.key === "Enter") done(true); if (e.key === "Escape") done(false); });
      input.addEventListener("blur", () => done(true));
    };
    title.addEventListener("click", rename);
    title.addEventListener("keydown", (e) => { if (e.key === "Enter") rename(); });
    const lastRead = store_get("progress:" + id, null);
    const firstSaved = (it.chapters || []).find((c) => c.saved)?.n;
    const actions = h("div", { class: "actions" });
    if (isText && firstSaved) actions.append(h("a", { class: "btn gold", href: `#/read/${id}/${lastRead || firstSaved}` }, icon("book"), lastRead ? "Continue reading" : "Read"));
    if (it.kind === "book" && it.total) actions.append(downloadMore(it));
    if (isText) actions.append(exportMenu(it));
    if (isText && it.downloaded) actions.append(h("button", { class: "btn ghost", type: "button", onclick: () => { tab = "audio"; store_set("item-tab:" + id, tab); draw(); } }, icon("voice"), "Audiobook"));
    if (!isText && it.kind !== "links") actions.append(h("button", { class: "btn ghost", type: "button", onclick: () => exportAndDownload(id, "zip") }, icon("down"), "Download as ZIP"));
    if (["book", "podcast", "articles"].includes(it.kind) && (it.kind !== "articles" || it.source_url.match(/rss|feed|xml|atom/i) || it.follow_updates))
      actions.append(h("button", { class: "btn ghost", type: "button", onclick: async () => { await runJob("check", { item_ids: [id] }, `Check ${it.title}`); toast("Checking for new content…"); } }, icon("refresh"), "Check for new"));
    actions.append(h("button", { class: "btn ghost", type: "button", onclick: () => api(`/api/items/${id}/open`, { method: "POST" }) }, icon("folder"), "Open folder"),
      h("button", { class: "btn danger", type: "button", onclick: async () => {
        if (!confirm(`Delete “${it.title}” and everything downloaded for it? This can't be undone.`)) return;
        try { await api(`/api/items/${id}`, { method: "DELETE" }); toast("Deleted."); location.hash = "#/library"; } catch (e) { toast(e.message, true); } } }, icon("trash"), "Delete"));
    const followable = ["book", "podcast"].includes(it.kind) || (it.kind === "articles" && /rss|feed|xml|atom/i.test(it.source_url));
    const follow = followable ? followToggle(it.kind === "podcast" ? "Download new episodes automatically" : "Check for new content every day and download it", it.follow_updates) : null;
    if (follow) follow.querySelector("input").addEventListener("change", async (e) => { await api(`/api/items/${id}`, { method: "PATCH", body: { follow_updates: e.target.checked } }); toast(e.target.checked ? "Following — new content downloads automatically." : "No longer following."); });

    const tabsAvail = [];
    if (isText) tabsAvail.push(["chapters", it.kind === "book" ? "Chapters" : it.kind === "wiki" ? "Articles" : it.kind === "mirror" ? "Pages" : "Articles"]);
    if (it.kind === "links") tabsAvail.push(["links", "Saved"]);
    if (it.files?.length) tabsAvail.push(["files", it.kind === "podcast" ? "Episodes" : "Files"]);
    if (isText) tabsAvail.push(["audio", "Audiobook"], ["glossary", "Name fixes"]);
    if (it.exports?.length) tabsAvail.push(["exports", "Exports"]);
    if (!tab || !tabsAvail.find((t) => t[0] === tab)) tab = tabsAvail[0]?.[0];
    const tabs = h("div", { class: "tabs", role: "tablist" }, tabsAvail.map(([k, l]) => h("button", { role: "tab", "aria-selected": String(k === tab), onclick: () => { tab = k; store_set("item-tab:" + id, k); draw(); } }, l)));
    const body = tab === "links" ? linksTab(it, draw) : tab === "chapters" ? chaptersTab(it) : tab === "files" ? filesTab(it) : tab === "audio" ? await audioTab(it) : tab === "glossary" ? glossaryTab(it) : tab === "exports" ? exportsTab(it) : h("div");

    el.replaceChildren(
      h("a", { href: "#/library", class: "muted small", style: { textDecoration: "none" } }, "← Library"),
      h("div", { class: "item-head", style: { marginTop: "18px" } }, coverFor(it),
        h("div", {}, h("div", { class: "kindline" }, h("b", {}, KIND[it.kind]), it.site ? ` · ${it.site}` : "", ` · updated ${timeAgo(it.updated)}`),
          title, it.author && h("p", { class: "muted", style: { margin: "6px 0 0" } }, it.author),
          h("div", { class: "facts" }, h("span", {}, h("b", {}, progressText(it))), it.words ? h("span", {}, h("b", {}, fmtNum(it.words)), " words") : null,
            it.new_available ? h("span", {}, h("b", { style: { color: "var(--field)" } }, `${it.new_available} new available`)) : null,
            it.source_url && h("a", { href: it.source_url, target: "_blank", rel: "noopener" }, "Source")),
          it.description && h("p", { class: "muted small", style: { maxWidth: "70ch" } }, it.description.slice(0, 500)),
          it.busy && h("div", { class: "note calm" }, "Gleaner is working on this right now — see Activity."),
          actions, follow && h("div", { style: { marginTop: "16px" } }, follow))),
      tabs, body);
  }
  await draw();
  return { el, onLibrary: draw, onJobs: (job) => { if (job && job.item_id === id && ["done", "failed", "cancelled"].includes(job.status)) draw(); } };
};

function downloadMore(it) {
  const wrap = h("div", { class: "menu" });
  const start = numInput({ value: Math.min((it.downloaded || 0) + 1, it.total), "aria-label": "From" });
  const end = numInput({ placeholder: String(it.total), "aria-label": "To" });
  const list = h("div", { class: "menu-list", hidden: true, style: { padding: "14px", minWidth: "280px" } },
    h("div", { class: "range" }, h("label", { class: "field" }, h("span", {}, "From"), start), h("label", { class: "field" }, h("span", {}, "To"), end)),
    h("button", { class: "btn gold", type: "button", style: { marginTop: "12px", width: "100%", justifyContent: "center", display: "flex" }, onclick: () => startAndShow("book", { url: it.source_url, item_id: it.id, start: Number(start.value) || 1, end: Number(end.value) || null, refresh: false }, it.title) }, "Download"));
  const btn = h("button", { class: "btn ghost", type: "button", "aria-expanded": "false", onclick: () => { list.hidden = !list.hidden; btn.setAttribute("aria-expanded", String(!list.hidden)); } }, icon("down"), "Download chapters");
  wrap.append(btn, list);
  return wrap;
}
async function exportAndDownload(id, format) {
  toast("Building the file…");
  try {
    const r = await api(`/api/items/${id}/export`, { method: "POST", body: { format } });
    const a = h("a", { href: r.url, download: r.name }); document.body.append(a); a.click(); a.remove();
    toast(`${r.name} (${r.size}) is ready.`);
  } catch (e) { toast(e.message, true, 7000); }
}
function exportMenu(it) {
  const wrap = h("div", { class: "menu" });
  const items = [["epub", "EPUB e-book", "For Kindle (via Send to Kindle), Apple Books, Kobo…"], ["html", "Print-ready page", "Open it and print → Save as PDF"], ["md", "Markdown", "For notes apps and AI tools"], ["txt", "Plain text", "For text-to-speech and anything else"], ["json", "JSON", "Structured data for your own scripts"], ["zip", "ZIP of everything", "All files, chapters and exports"]];
  const list = h("div", { class: "menu-list", hidden: true }, items.map(([f, l, s]) => h("button", { type: "button", onclick: () => { list.hidden = true; exportAndDownload(it.id, f); } }, l, h("small", {}, s))));
  const btn = h("button", { class: "btn ghost", type: "button", onclick: () => { list.hidden = !list.hidden; } }, icon("down"), "Export");
  document.addEventListener("click", (e) => { if (!wrap.contains(e.target)) list.hidden = true; });
  wrap.append(btn, list);
  return wrap;
}
function linksTab(it, redraw) {
  const links = it.links || [];
  if (!links.length) return h("p", { class: "muted" }, "Nothing saved yet. Use Discover, or paste a video or music link, then choose “Save to my list”.");
  return h("div", { class: "cards" }, links.map((l) => h("div", { style: { display: "grid", gap: "6px" } }, resultCard({ ...l, save: null }),
    h("button", { class: "btn small ghost", type: "button", style: { justifySelf: "start" }, onclick: async () => { await api(`/api/items/${it.id}/links/remove`, { method: "POST", body: { id: l.id } }); redraw(); } }, "Remove"))));
}
function chaptersTab(it) {
  const chapters = it.chapters || [];
  if (!chapters.length) return h("p", { class: "muted" }, "Nothing downloaded yet.");
  return h("ol", { class: "chapters" }, chapters.map((c) => h("li", { class: c.saved ? "" : "missing" }, h("span", { class: "n" }, c.n),
    c.saved ? h("a", { href: `#/read/${it.id}/${c.n}` }, c.title) : h("a", { "aria-disabled": "true", title: "Not downloaded yet" }, c.title))));
}
function filesTab(it) {
  const files = it.files || [];
  const cats = ["all", ...new Set(files.map((f) => f.category))];
  let cat = "all";
  const selected = new Set(files.filter((f) => !f.saved).map((f) => f.id));
  const table = h("table", { class: "files" });
  const count = h("span", { class: "muted small" });
  const raw = (f) => `/api/items/${it.id}/raw/${f.path.split("/").map(encodeURIComponent).join("/")}`;
  const drawTable = () => {
    const shown = files.filter((f) => cat === "all" || f.category === cat);
    const all = h("input", { type: "checkbox", "aria-label": "Select all", checked: shown.filter((f) => !f.saved).every((f) => selected.has(f.id)), onchange: (e) => { shown.forEach((f) => { if (!f.saved) e.target.checked ? selected.add(f.id) : selected.delete(f.id); }); drawTable(); } });
    table.replaceChildren(h("thead", {}, h("tr", {}, h("th", {}, all), h("th", {}, ""), h("th", {}, "Name"), h("th", {}, "Type"), h("th", {}, "Size"), h("th", {}, ""))),
      h("tbody", {}, shown.map((f) => {
        const preview = f.saved && f.category === "image" ? h("img", { class: "thumb", src: raw(f), alt: "", loading: "lazy" }) : h("div", { class: "thumb" });
        let player = null;
        if (f.saved && ["audio", "video"].includes(f.category)) player = h(f.category, { class: "player", controls: true, preload: "none", src: raw(f) });
        return h("tr", { class: f.saved ? "saved" : "" },
          h("td", {}, f.saved ? h("span", { title: "Saved", style: { color: "var(--field)" } }, icon("check")) : h("input", { type: "checkbox", checked: selected.has(f.id), "aria-label": `Select ${f.name}`, onchange: (e) => { e.target.checked ? selected.add(f.id) : selected.delete(f.id); count.textContent = `${selected.size} selected`; } })),
          h("td", {}, preview),
          h("td", { class: "name", title: f.url }, f.name, f.duration ? h("span", { class: "muted small" }, `  ${f.duration}`) : null, player),
          h("td", { class: "muted" }, f.category), h("td", { class: "muted" }, fmtBytes(f.bytes)),
          h("td", {}, f.saved ? h("a", { class: "btn small ghost", href: raw(f) + "?download=1" }, "Get") : null));
      })));
    count.textContent = `${selected.size} selected`;
  };
  const catChips = h("div", { class: "chips" }, cats.map((c) => h("button", { type: "button", class: "chip", "aria-pressed": String(c === cat), onclick: (e) => { cat = c; $$(".chip", catChips).forEach((b) => b.setAttribute("aria-pressed", "false")); e.currentTarget.setAttribute("aria-pressed", "true"); drawTable(); } }, c === "all" ? `All (${files.length})` : `${c} (${files.filter((f) => f.category === c).length})`)));
  const dl = h("button", { class: "btn gold", type: "button", onclick: () => { if (!selected.size) { toast("Select at least one file."); return; } startAndShow("download_files", { item_id: it.id, file_ids: [...selected] }, it.title); } }, icon("down"), "Download selected");
  drawTable();
  return h("div", { class: "stack" }, h("div", { class: "spread" }, catChips, h("div", { class: "row" }, count, dl)),
    it.kind === "media" ? h("div", { class: "note calm" }, "Each download is saved with a .license.txt file saying who made it and how to credit them.") : null, table);
}
async function audioTab(it) {
  const st = store.state || await api("/api/state");
  const wrap = h("div", { class: "stack" });
  if (!st.tts) { wrap.append(h("div", { class: "note bad" }, "No speech engine was found on this computer. On Linux, install espeak-ng (sudo apt install espeak-ng) and restart Gleaner.")); return wrap; }
  const voice = h("select", { "aria-label": "Voice" }, h("option", { value: "" }, "Default voice"));
  api("/api/tts/voices").then((v) => v.voices.forEach((name) => voice.append(h("option", { value: name, selected: name === st.settings.tts_voice }, name)))).catch(() => {});
  const rate = h("input", { type: "range", min: "-5", max: "5", value: st.settings.tts_rate || 0, "aria-label": "Speed" });
  const start = numInput({ value: 1 }), end = numInput({ placeholder: "last" });
  const tracks = it.audio || [];
  const rawA = (t) => `/api/items/${it.id}/raw/audio/${encodeURIComponent(t.file)}`;
  wrap.append(h("p", { class: "muted" }, "Turn chapters into audio files with the voices already on your computer. It runs offline — nothing is uploaded."),
    h("div", { class: "range" }, h("label", { class: "field" }, h("span", {}, "Voice"), voice), h("label", { class: "field" }, h("span", {}, "Speed"), rate),
      h("label", { class: "field" }, h("span", {}, "From"), start), h("label", { class: "field" }, h("span", {}, "To"), end)),
    h("div", { class: "row" }, h("button", { class: "btn gold", type: "button", onclick: () => startAndShow("audiobook", { item_id: it.id, voice: voice.value, rate: Number(rate.value), start: Number(start.value) || 1, end: Number(end.value) || null }, it.title) }, icon("voice"), "Make audiobook")),
    tracks.length ? h("div", { class: "section" }, h("h3", { style: { marginBottom: "10px" } }, `${tracks.length} audio chapters`),
      h("ol", { class: "chapters", style: { columns: 1 } }, tracks.map((t) => h("li", {}, h("span", { class: "n" }, t.n), h("span", { style: { flex: 1 } }, t.title), h("audio", { controls: true, preload: "none", src: rawA(t), style: { height: "32px" } }))))) : null);
  return wrap;
}
function glossaryTab(it) {
  const rows = h("div", { class: "stack" });
  const addRow = (find = "", replace = "") => rows.append(h("div", { class: "gloss" }, h("input", { type: "text", value: find, placeholder: "Replace this", "aria-label": "Find" }), h("input", { type: "text", value: replace, placeholder: "with this", "aria-label": "Replace with" }), h("button", { class: "btn small ghost", type: "button", onclick: (e) => e.currentTarget.parentElement.remove() }, "Remove")));
  (it.replacements.length ? it.replacements : [{}]).forEach((r) => addRow(r.find, r.replace));
  return h("div", { class: "stack" }, h("p", { class: "muted", style: { maxWidth: "62ch" } }, "Machine-translated novels often spell the same name three ways. Add a fix once and it's used in the reader, every export and audiobooks. Your downloaded text isn't changed."),
    rows, h("div", { class: "row" }, h("button", { class: "btn ghost", type: "button", onclick: () => addRow() }, "Add a fix"),
      h("button", { class: "btn gold", type: "button", onclick: async () => {
        const replacements = $$(".gloss", rows).map((r) => ({ find: r.children[0].value, replace: r.children[1].value })).filter((r) => r.find);
        await api(`/api/items/${it.id}`, { method: "PATCH", body: { replacements } }); toast("Name fixes saved."); } }, "Save fixes")));
}
function exportsTab(it) {
  return h("ul", { class: "chapters", style: { columns: 1 } }, it.exports.map((name) => h("li", {}, h("a", { href: `/api/items/${it.id}/raw/exports/${encodeURIComponent(name)}?download=1` }, name))));
}

// ------------------------------------------------------------------ Reader
let readerState = null;
async function openReader(id, n) {
  const box = $("#reader");
  const prefs = store_get("reader", { theme: "", size: 20 });
  box.className = "reader " + (prefs.theme || "");
  box.style.setProperty("--rsize", prefs.size + "px");
  box.hidden = false;
  document.body.style.overflow = "hidden";
  let ch;
  try { ch = await api(`/api/items/${id}/chapters/${n}`); }
  catch (e) { box.replaceChildren(h("div", { class: "reader-bar" }, h("button", { onclick: () => closeReader() }, "Close")), h("article", {}, h("p", {}, e.message))); return; }
  store_set("progress:" + id, n);
  if (!readerState || readerState.id !== id) {
    const item = await api(`/api/items/${id}`);
    readerState = { id, chapters: (item.chapters || []).filter((c) => c.saved) };
  }
  stopSpeaking();
  const select = h("select", { "aria-label": "Chapter", onchange: (e) => { location.hash = `#/read/${id}/${e.target.value}`; } },
    readerState.chapters.map((c) => h("option", { value: c.n, selected: c.n === n }, `${c.n}. ${c.title}`.slice(0, 80))));
  const themeBtn = h("button", { type: "button", title: "Switch between light, sepia and night", onclick: () => { const order = ["", "sepia", "night"]; prefs.theme = order[(order.indexOf(prefs.theme) + 1) % 3]; store_set("reader", prefs); box.className = "reader " + prefs.theme; } }, "Theme");
  const size = (d) => () => { prefs.size = Math.max(14, Math.min(30, prefs.size + d)); store_set("reader", prefs); box.style.setProperty("--rsize", prefs.size + "px"); };
  const article = h("article", {});
  article.append(h("h1", {}, ch.title || ""));
  if (ch.html) article.append(h("div", { html: ch.html }));
  else ch.paragraphs.forEach((p) => article.append(p.startsWith("## ") ? h("h2", {}, p.slice(3)) : p.startsWith("### ") ? h("h3", {}, p.slice(4)) : h("p", {}, p)));
  const speakBtn = h("button", { type: "button", onclick: () => toggleSpeak(article, speakBtn) }, "Read aloud");
  box.replaceChildren(
    h("div", { class: "reader-bar" }, h("button", { type: "button", onclick: () => closeReader() }, "← Back"), h("div", { class: "t" }, ch.item_title), select,
      speakBtn, h("button", { type: "button", onclick: size(-1), "aria-label": "Smaller text" }, "A−"), h("button", { type: "button", onclick: size(1), "aria-label": "Larger text" }, "A+"), themeBtn),
    article,
    h("div", { class: "pager" }, h("button", { type: "button", disabled: ch.prev === null, onclick: () => { location.hash = `#/read/${id}/${ch.prev}`; } }, "← Previous"),
      h("button", { type: "button", disabled: ch.next === null, onclick: () => { location.hash = `#/read/${id}/${ch.next}`; } }, "Next →")));
  box.scrollTo(0, 0);
  box.onkeydown = null;
  readerState.prev = ch.prev; readerState.next = ch.next;
}
document.addEventListener("keydown", (e) => {
  if ($("#reader").hidden || !readerState || e.target.matches("input, select, textarea")) return;
  if (e.key === "ArrowRight" && readerState.next !== null) location.hash = `#/read/${readerState.id}/${readerState.next}`;
  if (e.key === "ArrowLeft" && readerState.prev !== null) location.hash = `#/read/${readerState.id}/${readerState.prev}`;
  if (e.key === "Escape") closeReader();
});
function closeReader(navigate = true) {
  const box = $("#reader");
  if (box.hidden) return;
  stopSpeaking();
  box.hidden = true;
  document.body.style.overflow = "";
  if (navigate && readerState) location.hash = `#/library/${readerState.id}`;
}
let speaking = false;
function stopSpeaking() { if ("speechSynthesis" in window) speechSynthesis.cancel(); speaking = false; $$(".speaking").forEach((el) => el.classList.remove("speaking")); }
function toggleSpeak(article, btn) {
  if (!("speechSynthesis" in window)) { toast("Your browser can't read aloud."); return; }
  if (speaking) { stopSpeaking(); btn.textContent = "Read aloud"; return; }
  const blocks = $$("h1, h2, h3, p, li, blockquote", article).filter((el) => el.textContent.trim());
  speaking = true; btn.textContent = "Stop reading";
  let i = 0;
  const next = () => {
    if (!speaking || i >= blocks.length) { stopSpeaking(); btn.textContent = "Read aloud"; return; }
    const el = blocks[i++];
    $$(".speaking").forEach((x) => x.classList.remove("speaking"));
    el.classList.add("speaking");
    el.scrollIntoView({ block: "center", behavior: "smooth" });
    const u = new SpeechSynthesisUtterance(el.textContent);
    u.onend = next; u.onerror = next;
    speechSynthesis.speak(u);
  };
  next();
}

// ------------------------------------------------------------------ Settings
routes.settings = async () => {
  const st = await api("/api/state");
  store.state = st;
  const s = st.settings;
  let timer;
  const save = (patch, quiet) => { clearTimeout(timer); timer = setTimeout(async () => { await api("/api/settings", { method: "POST", body: patch }); if (!quiet) toast("Saved."); refreshState(); }, 350); };
  const num = (value, onchange, attrs = {}) => h("input", { type: "number", value, step: "any", onchange: (e) => onchange(Number(e.target.value)), ...attrs });
  const voice = h("select", { onchange: (e) => save({ tts_voice: e.target.value }) }, h("option", { value: "" }, "Default voice"));
  if (st.tts) api("/api/tts/voices").then((v) => v.voices.forEach((n) => voice.append(h("option", { value: n, selected: n === s.tts_voice }, n)))).catch(() => {});
  const bm = `javascript:(()=>{window.open('http://127.0.0.1:${location.port || 7878}/#/collect?url='+encodeURIComponent(location.href),'gleaner')})()`;
  const status = h("p", { class: "small muted" }, st.browser.connected ? "Connected." : st.browser.chrome_listening ? "Chrome is running with debugging on — Gleaner connects when a job starts." : "Not running yet — Gleaner starts it when you need it.");
  const alertsBtn = h("button", { class: "btn ghost", type: "button", onclick: async () => { if (!("Notification" in window)) return toast("This browser can't show desktop alerts."); const p = await Notification.requestPermission(); toast(p === "granted" ? "Desktop alerts are on." : "Alerts weren't allowed."); } }, "Turn on desktop alerts");
  const el = h("div", { class: "page" }, h("h1", {}, "Settings"),
    h("div", { class: "settings" },
      h("section", { class: "card" }, h("h3", {}, "Browser"), h("p", {}, "Gleaner reads pages through a real Chrome window, so your logins work and you can complete “verify you are human” checks yourself."),
        h("div", { class: "grid2" },
          h("label", { class: "field" }, h("span", {}, "Which browser"), h("select", { onchange: (e) => save({ browser_mode: e.target.value }) },
            h("option", { value: "cdp", selected: s.browser_mode === "cdp" }, "My Chrome (separate Gleaner profile)"), h("option", { value: "profile", selected: s.browser_mode === "profile" }, "Playwright's own Chromium window"))),
          h("label", { class: "field" }, h("span", {}, "Chrome debugging address"), h("input", { type: "text", value: s.cdp_url, onchange: (e) => save({ cdp_url: e.target.value }) }))),
        h("div", { style: { marginTop: "14px" } }, (() => { const t = followToggle("Start Chrome automatically when needed", s.auto_start_chrome); t.querySelector("input").onchange = (e) => save({ auto_start_chrome: e.target.checked }); return t; })()),
        status, h("button", { class: "btn ghost", type: "button", onclick: async () => { try { await api("/api/browser/start", { method: "POST" }); toast("Browser connected."); status.textContent = "Connected."; } catch (e) { toast(e.message, true, 9000); } refreshState(); } }, "Start browser now")),
      h("section", { class: "card" }, h("h3", {}, "Discover"), h("p", {}, "Choose which sources Discover searches. YouTube needs a free API key from Google (it takes about two minutes):"),
        h("ol", { class: "small muted", style: { margin: "0 0 14px", paddingLeft: "20px" } },
          h("li", {}, "Open ", h("a", { href: "https://console.cloud.google.com/apis/library/youtube.googleapis.com", target: "_blank", rel: "noopener" }, "YouTube Data API v3 in Google Cloud"), ", create a project if asked, and click Enable."),
          h("li", {}, "Go to APIs & Services → Credentials → Create credentials → API key, and paste the key below.")),
        h("div", { class: "grid2" },
          h("label", { class: "field" }, h("span", {}, "YouTube API key"), h("input", { type: "password", value: s.youtube_api_key || "", autocomplete: "off", placeholder: "AIza…", onchange: (e) => save({ youtube_api_key: e.target.value.trim() }) })),
          h("label", { class: "field" }, h("span", {}, "Wikipedia language"), h("input", { type: "text", value: s.discover_language || "en", maxlength: "12", onchange: (e) => save({ discover_language: e.target.value.trim() || "en" }) }))),
        h("div", { class: "chips", style: { marginTop: "16px" } }, discoverSourceChips(s, save))),
      h("section", { class: "card" }, h("h3", {}, "AI writer (optional)"), h("p", {}, "Create can write briefs with an AI model for much better scripts. Without one, it uses built-in templates. Your key stays on this computer."),
        h("div", { class: "grid2" },
          h("label", { class: "field" }, h("span", {}, "AI writer"), h("select", { onchange: (e) => save({ llm_provider: e.target.value }) },
            [["none", "None — built-in templates"], ["anthropic", "Claude (Anthropic API key)"], ["openai", "OpenAI or compatible (OpenAI, Ollama, LM Studio, OpenRouter…)"]]
              .map(([v, l]) => h("option", { value: v, selected: s.llm_provider === v }, l)))),
          h("label", { class: "field" }, h("span", {}, "API key"), h("input", { type: "password", value: s.llm_api_key || "", autocomplete: "off", placeholder: "Not needed for a local Ollama", onchange: (e) => save({ llm_api_key: e.target.value.trim() }) })),
          h("label", { class: "field" }, h("span", {}, "Model"), h("input", { type: "text", value: s.llm_model || "", placeholder: "e.g. claude-sonnet-5-5, gpt-4o-mini, llama3.1", onchange: (e) => save({ llm_model: e.target.value.trim() }) })),
          h("label", { class: "field" }, h("span", {}, "Address (OpenAI-compatible only)"), h("input", { type: "text", value: s.llm_base_url || "", placeholder: "https://api.openai.com/v1  or  http://localhost:11434/v1", onchange: (e) => save({ llm_base_url: e.target.value.trim() }) })))),
      h("section", { class: "card" }, h("h3", {}, "Pace"), h("p", {}, "Waiting between pages keeps sites from blocking you. Books default to 30 seconds; going much faster usually triggers more security checks."),
        h("div", { class: "grid2" },
          h("label", { class: "field" }, h("span", {}, "Between chapters (seconds)"), num(s.delays.book, (v) => save({ delays: { book: Math.max(5, v) } }), { min: "5" })),
          h("label", { class: "field" }, h("span", {}, "Between articles"), num(s.delays.articles, (v) => save({ delays: { articles: Math.max(2, v) } }), { min: "2" })),
          h("label", { class: "field" }, h("span", {}, "Between site pages"), num(s.delays.mirror, (v) => save({ delays: { mirror: Math.max(2, v) } }), { min: "2" })),
          h("label", { class: "field" }, h("span", {}, "Between files"), num(s.delays.files, (v) => save({ delays: { files: Math.max(0, v) } }), { min: "0" })),
          h("label", { class: "field" }, h("span", {}, "Retries when something fails"), num(s.retries, (v) => save({ retries: Math.max(0, Math.min(10, v)) }), { min: "0", max: "10" })),
          h("label", { class: "field" }, h("span", {}, "Largest file to download (MB)"), num(s.max_file_mb, (v) => save({ max_file_mb: Math.max(1, v) }), { min: "1" })))),
      h("section", { class: "card" }, h("h3", {}, "Daily updates"), h("p", {}, "Books, feeds and podcasts you follow are checked once a day, and anything new is downloaded."),
        h("div", { class: "row" }, (() => { const t = followToggle("Check every day at", s.autoupdate_enabled); t.querySelector("input").onchange = (e) => save({ autoupdate_enabled: e.target.checked }); return t; })(),
          h("input", { type: "time", value: s.autoupdate_time, style: { width: "130px" }, onchange: (e) => save({ autoupdate_time: e.target.value }) })),
        h("p", { class: "small muted", style: { marginTop: "12px" } }, "This runs while Gleaner is open. To run it even when Gleaner is closed, schedule the command ", h("code", {}, "python -m gleaner check"), " (see the README).")),
      h("section", { class: "card" }, h("h3", {}, "Audiobooks"), h("p", {}, st.tts ? "Uses the voices installed on this computer." : "No speech engine found. On Linux, install espeak-ng."),
        h("div", { class: "grid2" }, h("label", { class: "field" }, h("span", {}, "Voice"), voice),
          h("label", { class: "field" }, h("span", {}, "Speed"), h("input", { type: "range", min: "-5", max: "5", value: s.tts_rate, onchange: (e) => save({ tts_rate: Number(e.target.value) }) })))),
      h("section", { class: "card" }, h("h3", {}, "Alerts"), h("p", {}, "When a site asks you to prove you're human, Gleaner plays a chime and shows a banner. You can also get a desktop notification."),
        h("div", { class: "row" }, alertsBtn, (() => { const t = followToggle("Play a chime", store_get("sound", true)); t.querySelector("input").onchange = (e) => { store_set("sound", e.target.checked); if (e.target.checked) chime(); }; return t; })())),
      h("section", { class: "card" }, h("h3", {}, "Send pages to Gleaner"), h("p", {}, "Drag this button to your bookmarks bar. Click it on any page to open that page in Gleaner."),
        h("a", { class: "bookmarklet", href: bm, onclick: (e) => { e.preventDefault(); toast("Drag the button to your bookmarks bar."); } }, "＋ Gleaner")),
      h("section", { class: "card" }, h("h3", {}, "Library folder"), h("p", {}, h("code", {}, st.library)),
        h("button", { class: "btn ghost", type: "button", onclick: () => api("/api/library/open", { method: "POST" }) }, icon("folder"), "Open folder")),
      h("section", { class: "card" }, h("h3", {}, "About"), h("p", {}, `Gleaner ${st.version}. Free and open source. Use it for things you're allowed to keep: your own reading, public-domain and openly licensed media, and pages you want an offline copy of. It doesn't download from streaming services or get around paywalls or copy protection.`))));
  return { el };
};

function discoverSourceChips(s, save) {
  const labels = { youtube: "YouTube", peertube: "PeerTube", archive: "Internet Archive", dailymotion: "Dailymotion", podcasts: "Podcasts", radio: "Live radio",
    openverse_audio: "Openverse sounds", wikipedia: "Wikipedia", gutenberg: "Project Gutenberg", news: "News", commons: "Wikimedia Commons", openverse_images: "Openverse images" };
  const state = { ...(s.discover_sources || {}) };
  return Object.entries(labels).map(([id, label]) => h("button", { type: "button", class: "chip", "aria-pressed": String(state[id] !== false), onclick: (e) => {
    state[id] = e.currentTarget.getAttribute("aria-pressed") !== "true"; e.currentTarget.setAttribute("aria-pressed", String(state[id])); save({ discover_sources: { [id]: state[id] } }); } }, label));
}

// ------------------------------------------------------------------ boot
connectEvents();
refreshState();
refreshBadges();
setInterval(refreshState, 20000);
render();
