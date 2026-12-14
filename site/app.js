// Dev Tech Digest page.
// Reads data/videos.json, data/status.json and data/daily.json and renders them.
// All data is treated as untrusted text: the DOM is built with createElement and
// textContent only, and links are checked before use.
"use strict";

(function () {
  document.documentElement.classList.add("js");
  // ---------------------------------------------------------------- constants

  const TOPICS = ["AI models", "AI coding tools", "MCP", "Frameworks", "Dev tooling", "Other"];
  const TOPIC_SLUG = {
    "AI models": "models", "AI coding tools": "coding", "MCP": "mcp",
    "Frameworks": "frameworks", "Dev tooling": "tooling", "Other": "other",
  };
  const VIDEO_PREFIX = "https://www.youtube.com/";
  const STALE_MINUTES = 180; // the job runs hourly, so three missed runs means it is stuck
  const DESC_EXCERPT = 200;

  // Fallback card text when the pipeline gave no status_detail.
  const REASON_TEXT = {
    not_started: "Summary queued. It will be written on the next run.",
    no_api_key: "Summaries are switched off until an AI key is configured.",
    rate_limited: "The AI service is busy right now. It will retry on the next run.",
    daily_quota: "The free daily AI quota is used up. It will be summarized after the reset.",
    llm_error: "The AI service returned an error. It will retry on the next run.",
    invalid_output: "The AI answer could not be used. It will retry on the next run.",
    video_unavailable: "The video could not be read.",
    too_long: "The video is too long to summarize on the free tier.",
  };

  // The one piece of mutable state. Filters mirror the URL query string.
  const state = {
    videos: [],
    status: null,
    statusFailed: false,
    daily: null,
    haystack: new Map(), // video id -> lower-case search text, built once per load
    filter: { q: "", topic: "", channel: "" },
  };

  const $ = (id) => document.getElementById(id);

  // --------------------------------------------------------------------- load

  async function fetchJson(path) {
    const res = await fetch(path, { cache: "no-store" });
    if (!res.ok) throw new Error(path + " returned " + res.status);
    return res.json();
  }

  async function load() {
    showSkeletons();
    $("controls").hidden = false;
    const [videos, status, daily] = await Promise.allSettled([
      fetchJson("./data/videos.json"),
      fetchJson("./data/status.json"),
      fetchJson("./data/daily.json"),
    ]);

    // status.json and daily.json are optional: the list still renders without them.
    state.status = status.status === "fulfilled" && isObject(status.value) ? status.value : null;
    state.statusFailed = state.status === null;
    state.daily = daily.status === "fulfilled" && isObject(daily.value) ? daily.value : null;
    renderStatus();

    if (videos.status !== "fulfilled" || !isObject(videos.value) || !Array.isArray(videos.value.videos)) {
      renderLoadError();
      return;
    }
    state.videos = videos.value.videos.filter((v) => isObject(v) && typeof v.id === "string");
    state.videos.sort((a, b) => time(b.published_at) - time(a.published_at));
    state.haystack = new Map(state.videos.map((v) => [v.id, searchText(v)]));
    buildChannelSelect();
    render();
  }

  // -------------------------------------------------------------------- state

  function readUrl() {
    const p = new URLSearchParams(location.search);
    state.filter.q = (p.get("q") || "").slice(0, 100);
    state.filter.topic = TOPICS.includes(p.get("topic")) ? p.get("topic") : "";
    state.filter.channel = p.get("channel") || "";
  }

  // replaceState, not pushState: typing in the search box should not flood history.
  function writeUrl() {
    const p = new URLSearchParams();
    if (state.filter.q) p.set("q", state.filter.q);
    if (state.filter.topic) p.set("topic", state.filter.topic);
    if (state.filter.channel) p.set("channel", state.filter.channel);
    const qs = p.toString();
    history.replaceState(null, "", qs ? "?" + qs : location.pathname);
  }

  function setFilter(patch) {
    Object.assign(state.filter, patch);
    writeUrl();
    render();
  }

  function filtersActive() {
    return Boolean(state.filter.q || state.filter.topic || state.filter.channel);
  }

  // ------------------------------------------------------------------- filter

  function searchText(v) {
    const s = v.summary || {};
    const parts = [v.title, v.channel_name, s.tldr, s.watch_if];
    (s.key_points || []).forEach((k) => parts.push(k && k.text));
    (s.tools || []).forEach((t) => parts.push(t));
    return parts.filter((x) => typeof x === "string").join(" \n ").toLowerCase();
  }

  // Every word must match somewhere, so "mcp oauth" narrows instead of widening.
  function matches(v, ignoreTopic) {
    const f = state.filter;
    if (f.channel && v.channel_id !== f.channel) return false;
    if (!ignoreTopic && f.topic && topicOf(v) !== f.topic) return false;
    if (f.q) {
      const hay = state.haystack.get(v.id) || "";
      return f.q.toLowerCase().split(/\s+/).filter(Boolean).every((w) => hay.includes(w));
    }
    return true;
  }

  function topicOf(v) {
    const t = v.summary && v.summary.topic;
    return TOPICS.includes(t) ? t : null;
  }

  // ------------------------------------------------------------------- render

  function render() {
    syncControls();
    const shown = state.videos.filter((v) => matches(v, false));
    renderCount(shown.length);
    renderDaily();

    const feed = $("feed");
    feed.replaceChildren();
    feed.setAttribute("aria-busy", "false");
    // Filters are noise when there is nothing to filter.
    $("controls").hidden = state.videos.length === 0;

    if (state.videos.length === 0) {
      feed.append(message("No videos yet. The first fetch runs within the hour."));
      return;
    }
    if (shown.length === 0) {
      const btn = el("button", "btn", "Clear filters");
      btn.type = "button";
      btn.addEventListener("click", clearFilters);
      feed.append(message("Nothing matches these filters.", btn));
      return;
    }
    groupByDay(shown).forEach((g) => feed.append(renderGroup(g)));
  }

  function groupByDay(videos) {
    const groups = [];
    videos.forEach((v) => {
      const key = dayKey(new Date(time(v.published_at)));
      const last = groups[groups.length - 1];
      if (last && last.key === key) last.videos.push(v);
      else groups.push({ key, date: new Date(time(v.published_at)), videos: [v] });
    });
    return groups;
  }

  function renderGroup(g) {
    const section = el("section", "day");
    const h = el("h2", "day-title");
    h.append(el("span", null, dayLabel(g.date)));
    h.append(el("span", "day-count", plural(g.videos.length, "video")));
    section.append(h);
    g.videos.forEach((v) => section.append(renderCard(v)));
    return section;
  }

  function renderCard(v) {
    const url = safeVideoUrl(v.url);
    const card = el("article", "card");
    card.dataset.state = v.summary_status === "ok" && v.summary ? "ok" : v.summary_status || "pending";

    // Thumbnail: fixed 16:9 box, lazy image; the box keeps its size if the image fails.
    const thumb = el(url ? "a" : "div", "thumb");
    if (url) linkOut(thumb, url, "Watch: " + text(v.title));
    const src = safeThumbUrl(v.thumbnail_url);
    if (src) {
      const img = el("img");
      img.src = src; img.alt = ""; img.loading = "lazy"; img.decoding = "async";
      img.width = 480; img.height = 270;
      img.addEventListener("error", () => img.remove());
      thumb.append(img);
    }
    if (Number.isFinite(v.duration_seconds) && v.duration_seconds > 0) {
      thumb.append(el("span", "duration", clock(v.duration_seconds)));
    }
    card.append(thumb);

    const body = el("div", "body");
    body.append(renderMeta(v));
    const h = el("h3", "title");
    if (url) { const a = el("a", null, text(v.title)); linkOut(a, url); h.append(a); }
    else h.textContent = text(v.title);
    body.append(h);

    if (card.dataset.state === "ok") renderSummary(body, v, url);
    else if (card.dataset.state === "failed") renderFailed(body, v);
    else body.append(el("p", "note", detailText(v)));

    card.append(body);
    return card;
  }

  function renderMeta(v) {
    const meta = el("div", "meta");
    const topic = topicOf(v);
    if (topic) {
      const chip = el("span", "topic", topic);
      chip.dataset.topic = TOPIC_SLUG[topic];
      meta.append(chip);
    } else {
      meta.append(el("span", "topic", v.summary_status === "failed" ? "No summary" : "Queued"));
    }
    meta.append(el("span", "channel", text(v.channel_name)));
    const t = el("time", "when", relative(v.published_at));
    t.dateTime = text(v.published_at);
    t.title = fullDate(v.published_at);
    meta.append(t);
    return meta;
  }

  function renderSummary(body, v, url) {
    const s = v.summary;
    const tldr = el("p", "tldr", text(s.tldr));
    body.append(tldr);

    const notes = [];
    if (v.summary_mode === "description") notes.push("Based on the description only");
    if (s.coverage && Number.isFinite(s.coverage.end_seconds)) {
      notes.push("Summary covers the first " + Math.round(s.coverage.end_seconds / 60) + " min");
    }
    if (notes.length) {
      const row = el("p", "badges");
      notes.forEach((n) => row.append(el("span", "badge", n)));
      body.append(row);
    }

    const points = Array.isArray(s.key_points) ? s.key_points.filter(isObject) : [];
    if (points.length) {
      const det = el("details", "points");
      det.open = wide.matches;
      det.append(el("summary", null, plural(points.length, "key point")));
      const ul = el("ul");
      points.forEach((k) => {
        const li = el("li");
        if (url && Number.isInteger(k.t) && k.t >= 0) {
          const a = el("a", "ts", clock(k.t));
          linkOut(a, url + "&t=" + k.t + "s", "Open at " + clock(k.t));
          li.append(a);
        } else {
          li.append(el("span", "ts ts-none", ""));
        }
        li.append(el("span", "pt", text(k.text)));
        ul.append(li);
      });
      det.append(ul);
      body.append(det);
    }

    const tools = Array.isArray(s.tools) ? s.tools.filter((t) => typeof t === "string" && t) : [];
    if (tools.length) {
      const row = el("div", "tools");
      row.setAttribute("aria-label", "Tools mentioned");
      tools.forEach((t) => {
        const b = el("button", "tool", t);
        b.type = "button";
        b.title = "Search for " + t;
        b.addEventListener("click", () => searchFor(t));
        row.append(b);
      });
      body.append(row);
    }

    if (typeof s.watch_if === "string" && s.watch_if) {
      const p = el("p", "watch");
      p.append(el("strong", null, "Watch if: "), document.createTextNode(s.watch_if));
      body.append(p);
    }
  }

  function renderFailed(body, v) {
    const box = el("div", "note note-failed");
    box.append(el("strong", null, "No AI summary for this video. "));
    box.append(document.createTextNode(detailText(v)));
    body.append(box);
    const d = text(v.description).trim();
    if (d) {
      const cut = d.length > DESC_EXCERPT ? d.slice(0, DESC_EXCERPT).trimEnd() + "..." : d;
      body.append(el("p", "desc", cut));
    }
  }

  function detailText(v) {
    if (typeof v.status_detail === "string" && v.status_detail) return v.status_detail;
    return REASON_TEXT[v.status_reason] || REASON_TEXT.not_started;
  }

  function renderDaily() {
    const box = $("daily");
    const days = state.daily && Array.isArray(state.daily.days) ? state.daily.days.filter(isObject) : [];
    const newest = state.videos[0];
    // Only the newest day's digest, and only on the unfiltered view: with a filter it would talk about videos not shown.
    const entry = newest && days.find((d) => d.date === text(newest.published_at).slice(0, 10));
    if (!entry || filtersActive() || !text(entry.headline)) { box.hidden = true; return; }

    box.replaceChildren();
    const isToday = entry.date === dayKey(new Date());
    const label = el("p", "daily-label", isToday ? "Today in dev tech" : "Dev tech on " + dayLabel(new Date(entry.date + "T12:00:00")));
    const h = el("h2", "daily-title", text(entry.headline));
    h.id = "daily-title";
    box.append(label, h);
    const bullets = Array.isArray(entry.bullets) ? entry.bullets.filter((b) => typeof b === "string") : [];
    if (bullets.length) {
      const ul = el("ul");
      bullets.forEach((b) => ul.append(el("li", null, b)));
      box.append(ul);
    }
    box.hidden = false;
  }

  function renderCount(n) {
    const total = state.videos.length;
    $("result-count").textContent = filtersActive() ? n + " of " + plural(total, "video") : plural(total, "video");
    // Phones hide the idle total (the day headers already count) to give the chips room.
    $("result-count").dataset.idle = String(!filtersActive());
  }

  function renderLoadError() {
    const feed = $("feed");
    feed.setAttribute("aria-busy", "false");
    const btn = el("button", "btn", "Retry");
    btn.type = "button";
    btn.addEventListener("click", load);
    feed.replaceChildren(message("The video list could not be loaded. Check your connection and try again.", btn));
    $("controls").hidden = true;
    $("result-count").textContent = "";
  }

  function showSkeletons() {
    const feed = $("feed");
    if (feed.querySelector(".skeleton")) return; // the HTML already ships them on first load
    feed.setAttribute("aria-busy", "true");
    feed.replaceChildren();
    for (let i = 0; i < 3; i++) {
      const card = el("div", "card skeleton");
      card.setAttribute("aria-hidden", "true");
      const body = el("div", "body");
      ["w30", "w80 tall", "w95", "w60"].forEach((w) => body.append(el("span", "bar " + w)));
      card.append(el("div", "thumb"), body);
      feed.append(card);
    }
  }

  function message(textValue, action) {
    const box = el("div", "page-message");
    box.append(el("p", null, textValue));
    if (action) box.append(action);
    return box;
  }

  // ------------------------------------------------------------------- status

  // Picks one pill level and one plain sentence: the single most important thing to know.
  function statusSummary() {
    const s = state.status;
    if (!s) return { level: "unknown", text: "Status unavailable" };
    const age = minutesSince(s.last_run_at);
    if (age === null || age > STALE_MINUTES) {
      return { level: "error", text: age === null ? "Updates stalled" : "Updates stalled, last check " + ago(age) };
    }
    const waiting = s.counts && Number.isInteger(s.counts.pending) ? s.counts.pending : 0;
    const waitText = waiting ? " " + plural(waiting, "video") + " waiting." : "";
    const yt = s.youtube || {}, llm = s.llm || {};
    if (yt.state === "error") return { level: "warn", text: "Could not reach YouTube. Showing the last saved videos." };
    const llmText = {
      daily_quota: "AI summaries delayed: free daily quota used up.",
      rate_limited: "AI summaries delayed: the AI service is rate limiting us.",
      no_api_key: "AI summaries are off: no API key is set.",
      error: "AI summaries are failing right now.",
    }[llm.state];
    if (llmText) return { level: "warn", text: llmText + waitText };
    const broken = (Array.isArray(s.channels) ? s.channels : []).filter((c) => isObject(c) && c.state === "error");
    if (broken.length) {
      return { level: "warn", text: broken.length === 1 ? text(broken[0].name) + " could not be checked." : broken.length + " channels could not be checked." };
    }
    if (yt.state === "degraded") return { level: "warn", text: "Some channels are using the backup feed." };
    return { level: "ok", text: "Up to date, checked " + ago(age) };
  }

  function renderStatus() {
    const pill = $("status-pill");
    const sum = statusSummary();
    pill.dataset.level = sum.level;
    pill.querySelector(".pill-text").textContent = sum.text;
    renderStatusPanel();
  }

  function renderStatusPanel() {
    const panel = $("status-panel");
    panel.replaceChildren();
    const s = state.status;
    if (!s) {
      panel.append(el("p", "panel-lead", "The status file could not be loaded. The video list below is the last saved copy."));
      return;
    }
    const lead = el("p", "panel-lead");
    lead.append(el("strong", null, "Last check " + fullDate(s.last_run_at)));
    const age = minutesSince(s.last_run_at);
    if (age !== null) lead.append(document.createTextNode(" (" + ago(age) + ")"));
    if (typeof s.schedule === "string") lead.append(document.createTextNode(". Runs " + s.schedule + "."));
    panel.append(lead);

    const notices = (Array.isArray(s.notices) ? s.notices : []).filter((n) => isObject(n) && text(n.text));
    if (notices.length) {
      const ul = el("ul", "notices");
      notices.forEach((n) => {
        const li = el("li", "notice", text(n.text));
        li.dataset.level = ["info", "warning", "error"].includes(n.level) ? n.level : "info";
        ul.append(li);
      });
      panel.append(ul);
    }

    const channels = (Array.isArray(s.channels) ? s.channels : []).filter(isObject);
    if (channels.length) {
      panel.append(el("h3", "panel-h", "Channels"));
      const ul = el("ul", "channel-rows");
      channels.forEach((c) => {
        const li = el("li", "channel-row");
        li.dataset.state = c.state === "ok" ? "ok" : "error";
        const name = el("span", "c-name", text(c.name));
        name.title = text(c.name);
        const info = el("span", "c-info");
        const src = c.source === "rss" ? "feed" : c.source === "api" ? "API" : text(c.source);
        const checked = minutesSince(c.last_checked_at);
        // The dot already says OK; spell out only the error so the row stays on one line.
        info.textContent = [c.state === "ok" ? "" : "Error", src, checked === null ? "" : ago(checked),
          Number.isInteger(c.new_videos) ? c.new_videos + " new" : ""].filter(Boolean).join(" · ");
        li.append(name, info);
        if (c.state !== "ok" && text(c.message)) li.append(el("span", "c-msg", text(c.message)));
        ul.append(li);
      });
      panel.append(ul);
    }

    const llm = isObject(s.llm) ? s.llm : null;
    if (llm) {
      panel.append(el("h3", "panel-h", "AI summaries"));
      const bits = [];
      if (text(llm.model)) bits.push(llm.model);
      if (Number.isInteger(llm.requests_today)) bits.push(plural(llm.requests_today, "request") + " today");
      if (Number.isFinite(llm.video_seconds_today)) bits.push(Math.round(llm.video_seconds_today / 60) + " min of video today");
      panel.append(el("p", "panel-line", bits.join(" · ")));
      if (text(llm.message) && llm.state !== "ok") panel.append(el("p", "panel-line muted", llm.message));
    }

    if (typeof s.last_run_url === "string" && s.last_run_url.startsWith("https://")) {
      const a = el("a", "panel-link", "View last run");
      linkOut(a, s.last_run_url);
      panel.append(a);
    }
  }

  function toggleStatus(open) {
    const pill = $("status-pill");
    const want = typeof open === "boolean" ? open : pill.getAttribute("aria-expanded") !== "true";
    pill.setAttribute("aria-expanded", String(want));
    $("status-panel").hidden = !want;
  }

  // ------------------------------------------------------------------- events

  function syncControls() {
    const search = $("search");
    if (search.value !== state.filter.q) search.value = state.filter.q;
    $("channel").value = state.filter.channel;
    renderTopicChips();
  }

  function renderTopicChips() {
    const box = $("topics");
    // Counts follow the search and channel filters, so each chip says what clicking it would show.
    const pool = state.videos.filter((v) => matches(v, true));
    const chips = [["", "All", pool.length]].concat(
      TOPICS.map((t) => [t, t, pool.filter((v) => topicOf(v) === t).length]));
    box.replaceChildren();
    chips.forEach(([value, label, n]) => {
      const b = el("button", "chip");
      b.type = "button";
      b.setAttribute("aria-pressed", String(state.filter.topic === value));
      if (value) b.dataset.topic = TOPIC_SLUG[value];
      b.append(el("span", null, label), el("span", "chip-n", String(n)));
      // "All" is always clickable: it is the way out of a dead end.
      b.disabled = value !== "" && n === 0 && state.filter.topic !== value;
      b.addEventListener("click", () => setFilter({ topic: value }));
      box.append(b);
    });
  }

  function buildChannelSelect() {
    const sel = $("channel");
    const seen = new Map();
    state.videos.forEach((v) => { if (typeof v.channel_id === "string" && !seen.has(v.channel_id)) seen.set(v.channel_id, text(v.channel_name)); });
    sel.replaceChildren(new Option("All channels", ""));
    [...seen].sort((a, b) => a[1].localeCompare(b[1])).forEach(([id, name]) => sel.append(new Option(name, id)));
    if (state.filter.channel && !seen.has(state.filter.channel)) state.filter.channel = "";
  }

  function searchFor(term) {
    setFilter({ q: term });
    $("controls").scrollIntoView({ block: "start" });
    window.scrollTo({ top: 0 });
  }

  function clearFilters() {
    setFilter({ q: "", topic: "", channel: "" });
    $("search").focus();
  }

  function bindEvents() {
    let timer = 0;
    $("search").addEventListener("input", (e) => {
      clearTimeout(timer);
      const value = e.target.value;
      timer = setTimeout(() => setFilter({ q: value.slice(0, 100) }), 120);
    });
    $("search").addEventListener("keydown", (e) => {
      if (e.key === "Escape") { e.preventDefault(); e.target.value = ""; setFilter({ q: "" }); }
    });
    $("channel").addEventListener("change", (e) => setFilter({ channel: e.target.value }));
    $("status-pill").addEventListener("click", () => toggleStatus());

    document.addEventListener("keydown", (e) => {
      const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName);
      if (e.key === "/" && !typing && !e.metaKey && !e.ctrlKey && !e.altKey) { e.preventDefault(); $("search").focus(); }
      if (e.key === "Escape" && $("status-pill").getAttribute("aria-expanded") === "true") { toggleStatus(false); $("status-pill").focus(); }
    });
    document.addEventListener("click", (e) => {
      if (!e.target.closest(".status")) toggleStatus(false);
    });

    // Key points start open on wide screens and folded on phones.
    wide.addEventListener("change", () => document.querySelectorAll("details.points").forEach((d) => { d.open = wide.matches; }));
    // Keep "checked 12 min ago" honest while the tab stays open.
    setInterval(renderStatus, 60000);
  }

  // ------------------------------------------------------------------ helpers

  const wide = window.matchMedia("(min-width: 700px)");

  function el(tag, cls, content) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (content !== undefined) node.textContent = content;
    return node;
  }

  function linkOut(a, href, label) {
    a.href = href;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    if (label) a.setAttribute("aria-label", label);
  }

  function safeVideoUrl(u) {
    return typeof u === "string" && u.startsWith(VIDEO_PREFIX) ? u : null;
  }

  function safeThumbUrl(u) {
    try {
      const p = new URL(u);
      return p.protocol === "https:" && (p.hostname === "ytimg.com" || p.hostname.endsWith(".ytimg.com")) ? p.href : null;
    } catch (_) { return null; }
  }

  function isObject(x) { return x !== null && typeof x === "object" && !Array.isArray(x); }
  function text(x) { return typeof x === "string" ? x : ""; }
  function time(iso) { const t = Date.parse(iso); return Number.isNaN(t) ? 0 : t; }
  function plural(n, word) { return n + " " + word + (n === 1 ? "" : "s"); }

  function minutesSince(iso) {
    const t = Date.parse(iso);
    return Number.isNaN(t) ? null : Math.max(0, Math.round((Date.now() - t) / 60000));
  }

  function ago(min) {
    if (min < 1) return "just now";
    if (min < 60) return min + " min ago";
    if (min < 48 * 60) return Math.round(min / 60) + " h ago";
    return Math.round(min / 1440) + " d ago";
  }

  function relative(iso) {
    const m = minutesSince(iso);
    return m === null ? "" : ago(m);
  }

  function fullDate(iso) {
    const t = Date.parse(iso);
    return Number.isNaN(t) ? "" : new Date(t).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" });
  }

  function dayKey(d) {
    return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
  }

  function dayLabel(d) {
    const today = new Date();
    const yesterday = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 1);
    if (dayKey(d) === dayKey(today)) return "Today";
    if (dayKey(d) === dayKey(yesterday)) return "Yesterday";
    return d.toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" });
  }

  function clock(sec) {
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    const mm = String(m).padStart(2, "0"), ss = String(s).padStart(2, "0");
    return h ? h + ":" + mm + ":" + ss : mm + ":" + ss;
  }

  // --------------------------------------------------------------------- start

  function start() {
    readUrl();
    bindEvents();
    const repo = document.querySelector('meta[name="repo-url"]');
    if (repo && repo.content.startsWith("https://")) { $("repo-link").href = repo.content; $("repo-link").hidden = false; }
    load();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
