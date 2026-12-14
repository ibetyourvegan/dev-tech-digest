"use strict";

const $ = id => document.getElementById(id);
const topics = ["AI models", "AI coding tools", "MCP", "Frameworks", "Dev tooling", "Other"];
const params = new URLSearchParams(location.search);
const systemTheme = matchMedia("(prefers-color-scheme: dark)");
const state = {
  videos: [], status: null, updated: "", daily: null,
  rows: new Map(), avatars: new Map(),
  view: params.get("view") === "ready" ? "ready" : "all",
  saved: new Set((read("saved") || "").split(",").filter(Boolean)),
  theme: read("theme")
};

function read(key) {
  try {
    return localStorage.getItem("digest." + key);
  } catch {
    return null;
  }
}

function store(key, value) {
  try {
    localStorage.setItem("digest." + key, value);
    return true;
  } catch {
    return false; // Private browsing may allow only in-memory bookmarks.
  }
}

function applyTheme() {
  const dark = state.theme ? state.theme === "dark" : systemTheme.matches;
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  const button = $("theme");
  if (button) {
    button.setAttribute("aria-label", dark ? "Use light theme" : "Use dark theme");
    button.querySelector("use").setAttribute("href", "./icons.svg#" + (dark ? "sun" : "moon"));
  }
}
applyTheme();

// Only text and validated URLs cross the boundary from JSON to the page.
function text(value) {
  return typeof value === "string" ? value.replace(/[\u2013\u2014]/g, "-").trim() : "";
}

function list(value) {
  return Array.isArray(value) ? value.filter(Boolean) : [];
}

function el(tag, className, content) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (content !== undefined) node.textContent = content;
  return node;
}

function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS(svg.namespaceURI, "use");
  svg.setAttribute("class", "icon " + name);
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  use.setAttribute("href", "./icons.svg#" + name);
  svg.append(use);
  return svg;
}

function button(label, className, action) {
  const node = el("button", className, label);
  node.type = "button";
  node.addEventListener("click", action);
  return node;
}

function youtube(video, seconds) {
  const address = "https://www.youtube.com/watch?v=" + video.id;
  if (typeof video.id !== "string" || !/^[\w-]{11}$/.test(video.id) || video.url !== address) return "";
  return Number.isSafeInteger(seconds) && seconds >= 0 ? address + "&t=" + seconds + "s" : address;
}

function thumbnailURL(value) {
  if (typeof value !== "string") return "";
  try {
    const url = new URL(value);
    if (url.protocol === "https:" && url.hostname.endsWith(".ytimg.com") &&
        !url.username && !url.password && !url.port) return url.href;
  } catch { /* Leave the artwork in place when the URL is missing or malformed. */ }
  return "";
}

// Check each channel once. A missing or invalid picture keeps the channel initial.
function channelPictures(channels) {
  const pictures = new Map();
  if (!channels || typeof channels !== "object" || Array.isArray(channels)) return pictures;
  for (const [id, channel] of Object.entries(channels)) {
    const value = channel?.avatar_url;
    if (typeof value !== "string") continue;
    try {
      const url = new URL(value);
      if (url.protocol === "https:" && url.hostname === "yt3.ggpht.com" &&
          !url.username && !url.password && !url.port) pictures.set(id, url.href);
    } catch { /* Ignore malformed URLs. */ }
  }
  return pictures;
}

function link(url, label, className) {
  const node = el(url ? "a" : "span", className, label);
  if (url) {
    node.href = url;
    node.target = "_blank";
    node.rel = "noopener noreferrer";
  }
  return node;
}

function clock(seconds) {
  const pad = n => String(n).padStart(2, "0");
  const hours = Math.floor(seconds / 3600);
  return (hours ? hours + ":" : "") + pad(Math.floor(seconds / 60) % 60) + ":" + pad(seconds % 60);
}

function date(iso, withTime = false) {
  const time = Date.parse(text(iso));
  if (!Number.isFinite(time)) return "Date unavailable";
  const options = { month: "short", day: "numeric", year: "numeric" };
  if (withTime) Object.assign(options, { hour: "numeric", minute: "2-digit", timeZoneName: "short" });
  return new Date(time).toLocaleString("en-US", options);
}

function count(n, noun) {
  return n + " " + noun + (n === 1 ? "" : "s");
}

function ready(video) {
  return video.summary_status === "ok" && Boolean(text(video.summary?.tldr));
}

// The pipeline never stores "ok" without a one-sentence summary. If the data ever breaks that
// rule, call it failed: "queued" would promise a summary that is not coming.
function summaryFailed(video) {
  return video.summary_status === "failed" || (video.summary_status === "ok" && !ready(video));
}

function searchText(video) {
  const summary = video.summary || {};
  const fields = [video.title, video.channel_name, summary.tldr, summary.topic, summary.watch_if,
    ...list(summary.tools), ...list(summary.key_points).map(point => point.text)];
  if (!ready(video)) fields.push(text(video.description).replace(/https?:\/\/\S+/g, " "));
  return fields.map(text).join(" ").toLowerCase();
}

function updateBookmark(save, video) {
  const saved = state.saved.has(video.id);
  save.setAttribute("aria-pressed", String(saved));
  save.title = saved ? "Remove from saved" : "Save for later";
}

function bookmark(video) {
  const save = button("", "icon-button save", toggle);
  save.append(icon("bookmark"));
  // A pick and a local match may refer to the same video.
  save.dataset.video = video.id;
  save.setAttribute("aria-label", "Save for later, " + text(video.title));
  function toggle() {
    const remove = state.saved.has(video.id);
    if (remove) state.saved.delete(video.id);
    else state.saved.add(video.id);
    for (const other of document.querySelectorAll(".save")) {
      if (other.dataset.video === video.id) updateBookmark(other, video);
    }
    state.temporary = !store("saved", [...state.saved].join(","));
    if (!state.focus && state.view === "saved") {
      const index = [...document.querySelectorAll(".save")].indexOf(save);
      filterFeed();
      const others = document.querySelectorAll(".save");
      (others[index] || others[index - 1] || document.querySelector('[data-view="saved"]')).focus();
    } else {
      updateCounts();
    }
    $("announcement").textContent = remove ? "Removed from saved" :
      (state.temporary ? "Saved for this tab only" : "Saved on this device");
  }
  updateBookmark(save, video);
  return save;
}

// Video rows
function thumbnail(video, url, loading = "lazy") {
  const frame = link(url, "", "thumbnail");
  if (url) {
    frame.tabIndex = -1; // The adjacent title has the same destination.
    frame.setAttribute("aria-label", "Watch " + text(video.title) + " on YouTube");
  }
  const art = el("img", "placeholder");
  art.src = "./signal.svg";
  art.alt = "";
  frame.append(art);
  const source = thumbnailURL(video.thumbnail_url);
  if (source) {
    const image = el("img", "photo");
    image.alt = "";
    image.loading = loading;
    image.decoding = "async";
    // YouTube can serve a 120 px grey placeholder for a missing high-res image.
    image.addEventListener("load", () => {
      if (image.naturalWidth > 120 || source.endsWith("/default.jpg")) image.classList.add("loaded");
    });
    image.src = source;
    frame.append(image);
  }
  if (url) {
    const play = el("span", "play");
    play.append(icon("play"));
    if (Number.isSafeInteger(video.duration_seconds) && video.duration_seconds > 0) {
      play.append(clock(video.duration_seconds));
    }
    frame.append(play);
  }
  return frame;
}

function byline(video, labels) {
  const line = el("span", "byline");
  const name = text(video.channel_name);
  const avatar = el("span", "avatar", [...name][0]?.toUpperCase());
  avatar.setAttribute("aria-hidden", "true");
  const source = state.avatars.get(video.channel_id);
  if (source) {
    const image = el("img");
    image.alt = "";
    image.loading = "lazy";
    image.decoding = "async";
    image.addEventListener("load", () => image.classList.add("loaded"));
    image.src = source;
    avatar.append(image);
  }
  const credit = el("span", "credit");
  credit.append(el("span", "channel", name), publicationDate(video));
  const details = el("span", "publication");
  details.append(credit, labels);
  line.append(avatar, details);
  return line;
}

// Date.parse also accepts loose prose and rolls dates like February 30 into March.
function publicationTime(value) {
  const utc = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?Z$/;
  if (typeof value !== "string" || !utc.test(value)) return NaN;
  const ms = Date.parse(value);
  if (!Number.isFinite(ms) || ms < Date.UTC(2005, 0, 1)) return NaN; // No YouTube uploads before 2005.
  if (new Date(ms).toISOString().slice(0, 19) !== value.slice(0, 19)) return NaN;
  return ms;
}

function preparePublication(video) {
  video.publishedTime = publicationTime(video.published_at);
  if (!Number.isFinite(video.publishedTime)) video.published_at = "";
}

function publicationDate(video) {
  const stamp = el("span", "published");
  const published = el("time");
  const age = el("span", "age");
  age.setAttribute("aria-hidden", "true");
  stamp.append(published, age, el("span", "sr"));
  if (!Number.isFinite(video.publishedTime)) {
    published.textContent = "Date unavailable";
    return stamp;
  }
  published.dateTime = video.published_at;
  published.title = date(published.dateTime, true);
  published.textContent = date(published.dateTime);
  if (new Date(video.publishedTime).getFullYear() === new Date(Date.now()).getFullYear()) {
    const [day, year] = published.textContent.split(", ");
    published.replaceChildren(day, el("span", "year", ", " + year));
  }
  return stamp;
}

const MINUTE = 60000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

function videoAge(published, now) {
  const age = now - published;
  // A clock earlier than the list itself could make old uploads look new.
  if (!Number.isFinite(age) || age < 0 || now < state.listTime) return null;
  const unit = age < HOUR ? MINUTE : age < DAY ? HOUR : DAY;
  const name = unit === MINUTE ? "minute" : unit === HOUR ? "hour" : "day";
  const n = Math.floor(age / unit);
  return {
    short: n ? n + name[0] + " ago" : "just now",
    spoken: n ? count(n, name) + " ago" : "just now",
    isNew: age < DAY,
    next: published + (n + 1) * unit
  };
}

function showAge(group, age) {
  const label = group.querySelector(".age");
  const value = age ? "(" + age.short + ")" : "";
  if (label.textContent === value) return;
  label.textContent = value;
  group.querySelector(".published .sr").textContent = age ? "(" + age.spoken + ")" : "";
  const marker = group.querySelector(".freshness");
  const word = age?.isNew ? "New" : "";
  if (!marker && word) group.querySelector(".labels").append(el("span", "freshness", word));
  if (marker && marker.textContent !== word) marker.textContent = word;
}

// Keep filtered-out cards current too. For you builds separate copies of its matches.
function refreshAges() {
  clearTimeout(state.ageTimer);
  if (document.hidden) return;
  const now = Date.now();
  let next = now < state.listTime ? state.listTime : Infinity;
  function update(row, published) {
    const age = videoAge(published, now);
    if (age) next = Math.min(next, age.next);
    else if (published > now) next = Math.min(next, published);
    if (row) showAge(row, age);
  }
  for (const video of state.videos) update(state.rows.get(video), video.publishedTime);
  for (const row of document.querySelectorAll(".personal .video, #paste[open] .video")) {
    update(row, Date.parse(row.querySelector("time").dateTime));
  }
  // Uploads can cross a boundary between status ticks. One timer covers the whole list.
  if (next <= now + MINUTE) state.ageTimer = setTimeout(refreshAges, next - Date.now());
}

function meta(video, standalone) {
  const group = el("div", "meta");
  const labels = el("span", "labels");
  group.append(byline(video, labels));
  if (ready(video)) {
    const topic = text(video.summary.topic);
    if (topics.includes(topic)) {
      const style = "tag topic-" + topics.indexOf(topic);
      const tag = standalone ? el("span", style, topic) : button(topic, style, () => choose("topic", topic));
      if (!standalone) tag.title = "Filter by " + topic;
      labels.append(tag);
    }
  } else {
    const failed = summaryFailed(video);
    const tag = el("span", failed ? "tag failed" : "tag queued", failed ? "Summary failed" : "Summary queued");
    tag.prepend(icon(failed ? "info" : "clock"));
    labels.append(tag);
  }
  showAge(group, videoAge(video.publishedTime, Date.now()));
  return group;
}

// A single URL result has no place in Saved and no list to filter.
function card(video, standalone = false) {
  const url = youtube(video);
  const article = el("article", "video");
  // Keep each channel's avatar and fallback art consistent across filter changes.
  const seed = [...text(video.channel_id)].reduce((sum, ch) => sum + ch.charCodeAt(0), 0);
  article.dataset.color = seed % 7;
  const title = el("h2");
  title.append(link(url, text(video.title)));
  const media = el("div", "media");
  media.append(thumbnail(video, url));
  article.append(media, meta(video, standalone));
  if (!standalone) article.append(bookmark(video));
  article.append(title);
  const stats = metrics(video);
  if (stats) media.append(stats);
  const body = el("div", "body");
  if (ready(video)) renderSummary(body, video, standalone);
  else renderWaiting(body, video);
  article.append(body);
  return article;
}

function disclosure(label, symbol) {
  const details = el("details");
  const toggle = el("summary", "", label);
  toggle.prepend(icon(symbol));
  toggle.append(icon("down"));
  details.append(toggle);
  return details;
}

function coverageNote(video) {
  const s = video.summary;
  const notes = [];
  if (video.summary_mode === "description") notes.push("Based on the description only");
  if (Number.isSafeInteger(s.coverage?.end_seconds)) {
    const end = s.coverage.end_seconds;
    notes.push("Covers only the first " + (end % 60 ? clock(end) : count(end / 60, "minute")));
  }
  return notes.join(" · ");
}

function renderSummary(body, video, standalone) {
  const s = video.summary;
  const note = coverageNote(video);
  if (note) body.append(el("p", "caution", note));
  body.append(el("p", "excerpt", text(s.tldr)));

  const points = keyPoints(video);
  const details = disclosure(points.length ? count(points.length, "key point") : "Summary details", "list");
  const panel = el("div", "expanded");
  if (text(s.watch_if)) {
    const watch = el("p", "watch");
    const audience = text(s.watch_if).replace(/^watch if\b[: ,]*/i, "");
    watch.append(el("strong", "", "Watch if "), audience.replace(/^You(r?)\b/, "you$1"));
    panel.append(watch);
  }
  panel.append(pointList(video, points));
  const source = el("div", "source", text(s.model) ? "Summarized by " + text(s.model) : "AI summary");
  if (youtube(video)) {
    const watch = link(youtube(video), "Watch on YouTube", "watch-link");
    watch.append(icon("out"));
    source.append(watch);
  }
  panel.append(source);
  details.append(panel);
  const actions = el("div", "actions");
  const first = points.find(point => validTime(video, point.t));
  actions.append(details);
  if (first) actions.append(momentButton(video, first, points, "quick-play"));
  const tools = list(s.tools).map(text).filter(Boolean);
  if (tools.length) actions.append(toolList(tools, standalone));
  body.append(actions);
}

function toolList(tools, standalone) {
  const group = el("div", "tools");
  group.setAttribute("role", "group");
  group.setAttribute("aria-label", "Tools mentioned");
  for (const name of tools) {
    const tool = standalone ? el("span", "tool", name) : button(name, "tool", () => choose("tool", name));
    if (!standalone) tool.title = "Filter by " + name;
    group.append(tool);
  }
  if (standalone) group.classList.add("full");
  else if (tools.length > 3) {
    const more = button("+" + (tools.length - 3), "tool more", () => {
      group.classList.add("full");
      group.children[3].focus();
      more.hidden = true;
    });
    // Voice control finds a button by the text it shows, so the name starts with that text.
    more.setAttribute("aria-label", more.textContent + " more tools");
    group.append(more);
  }
  return group;
}

// Why one video has no summary (its status_reason), shown on the card. The state of the
// whole run has its own, shorter wording for the status button: see aiIssues below.
const reasons = {
  no_api_key: "AI key missing at last check",
  rate_limited: "AI rate limit reached",
  daily_quota: "Daily AI quota reached",
  llm_error: "AI service error",
  invalid_output: "Unusable AI response",
  video_unavailable: "Video unavailable",
  too_long: "Video exceeds the length limit"
};

function renderWaiting(body, video) {
  const description = text(video.description);
  const reason = Object.hasOwn(reasons, text(video.status_reason)) ? reasons[video.status_reason] : "";
  const failed = summaryFailed(video);
  const detail = text(video.status_detail) || reason || (failed ? "No usable summary." : "Waiting for processing.");
  if (!description) {
    body.append(el("p", "excerpt", detail));
    return;
  }
  // Creators often lead with a sponsor link. Keep it in the full description,
  // but use the first substantial piece of prose as the labeled preview.
  // Links split the description into pieces. Take the first piece of at least 80 characters
  // that does not open with sponsor talk.
  const chunks = description.split(/https?:\/\/\S+/).map(text);
  const excerpt = chunks.find(part => part.length >= 80 && !/sponsor/i.test(part.slice(0, 60)));
  if (excerpt) {
    const preview = el("p", "excerpt preview");
    // Show its first sentence (at least 60 characters, so "Hi!" is not the preview). Without
    // a sentence end, show the piece, minus the one to three words that only introduced the
    // link that followed ("Get the code here:").
    const sentence = excerpt.match(/^.{60,}?[.!?](?=\s|$)/);
    const snippet = sentence ? sentence[0] : excerpt.replace(/\s+\S+(?:\s+\S+){0,2}:$/, "…");
    preview.append(el("strong", "", "From the channel"), " ", snippet);
    body.append(preview);
  }
  const actions = el("div", "actions");
  const chapters = creatorChapters(video, description);
  const details = chapters.length ? disclosure(count(chapters.length, "chapter"), "list") :
    disclosure("Video description", "description");
  const content = el("div", "expanded");
  if (chapters.length) {
    content.append(el("h3", "", "Chapters from the channel"), pointList(video, chapters));
    const original = disclosure("Video description", "description");
    original.append(el("p", "", description));
    content.append(original);
  } else {
    content.append(el("p", "", description));
  }
  content.append(el("p", "source", detail));
  details.append(content);
  actions.append(details);
  if (reason || failed) actions.append(el("span", "reason", reason || detail));
  body.append(actions);
}

// Descriptions arrive without line breaks. Only treat a sequence starting at
// zero as chapters. A lone clock time or a posting schedule is not a chapter.
function creatorChapters(video, description) {
  const pattern = /(?:^|\s)((?:\d{1,2}:)?\d{1,2}:[0-5]\d)\s+(?![ap]m\b)/gi;
  const matches = [...description.matchAll(pattern)];
  if (matches.length < 3) return [];
  const chapters = [];
  for (const [index, match] of matches.entries()) {
    const t = match[1].split(":").reduce((n, value) => n * 60 + Number(value), 0);
    if (index === 0 ? t !== 0 : t <= chapters[index - 1].t) return [];
    if (video.duration_seconds && t >= video.duration_seconds) return [];
    const line = description.slice(match.index + match[0].length, matches[index + 1]?.index);
    // A title ends at the next timestamp. Creators often close the list with a ~~~ divider,
    // a 🔗 block or a link, so those end a title too.
    const title = line.split(/~{3,}|🔗|https?:\/\//)[0].replace(/^-\s*/, "").trim();
    if (!title) return [];
    chapters.push({ t, text: title.length > 110 ? title.slice(0, 110) + "…" : title });
  }
  // Nothing marks the end of the last title, so the text after the list can run into it.
  // Keep it no longer than the longest title before it, cut at a whole word.
  const last = chapters.at(-1);
  const longest = Math.max(...chapters.slice(0, -1).map(chapter => chapter.text.length));
  if (last.text.length > longest) last.text = last.text.slice(0, longest).replace(/\s+\S*$/, "") + "…";
  return chapters;
}

// Report the last pipeline run independently of the visible video snapshot.
// The two JSON files can come from different runs.
// These are the states of a whole run (status.llm.state), worded to fit the status button.
const aiIssues = {
  rate_limited: "AI rate limit reached", daily_quota: "AI quota reached",
  no_api_key: "AI summaries paused", error: "AI service error"
};

// Whole minutes since a time in the data. NaN when the time cannot be read, and never
// negative: the reader's clock may be a little behind the server's.
function minutesSince(iso) {
  return Math.max(0, Math.floor((Date.now() - Date.parse(text(iso))) / 60000));
}

function minutesAgo(minutes) {
  if (minutes < 1) return "just now";
  if (minutes < 60) return minutes + " min ago";
  if (minutes < 1440) return count(Math.floor(minutes / 60), "hour") + " ago";
  return count(Math.floor(minutes / 1440), "day") + " ago";
}

function health(status) {
  if (!status) return ["Status unavailable"];
  const issues = [];
  const age = minutesSince(status.last_run_at);
  if (!Number.isFinite(age)) issues.push("Last check unknown");
  else if (age >= 180) issues.push("Updates stalled", "Last check " + minutesAgo(age));

  const llm = text(status.llm?.state);
  if (Object.hasOwn(aiIssues, llm)) issues.push(aiIssues[llm]);
  const channels = list(status.channels);
  const failed = channels.filter(channel => channel.state === "error");
  if (status.youtube?.state === "error") issues.push("YouTube unavailable");
  else if (failed.length) issues.push(count(failed.length, "channel") + " missed");
  else if (status.youtube?.state === "degraded") issues.push("Using backup feeds");
  if (!issues.length && list(status.notices).some(n => n.level !== "info")) issues.push("Update warning");
  return issues;
}

function updateStatus() {
  const status = state.status;
  const issues = health(status);
  const channels = list(status?.channels).length;
  const age = minutesSince(status?.last_run_at);
  const queued = state.videos.filter(v => v.summary_status === "pending").length;
  const paused = state.videos.some(v => !ready(v) && v.status_reason === "no_api_key");
  const normal = ["Checked " + minutesAgo(age)];
  if (queued) normal.push(queued + " queued");
  else if (channels) normal.push(count(channels, "channel"));
  $("status").classList.toggle("warning", Boolean(issues.length || paused));
  $("health").textContent = (issues.length ? issues.slice(0, 2) : normal).join("  ·  ");
  $("status").disabled = false;
}

// A tab that stays open keeps the status it loaded, and after three hours that looks like a
// stalled pipeline. So the minute timer reads status.json again, at most every ten minutes
// and only while someone is looking. A failed read keeps the status we have.
const STATUS_REFRESH_MS = 10 * 60 * 1000;

async function refreshStatus() {
  if ($("status").disabled || document.hidden) return;
  if (Date.now() - state.statusChecked < STATUS_REFRESH_MS) return;
  state.statusChecked = Date.now();
  const run = state.run;
  const status = await json("status");
  if (state.run !== run || status?.schema_version !== 1) return; // a reload started, or nothing usable came
  state.status = status;
  updateStatus();
}

function renderReport() {
  const status = state.status;
  const panel = $("report-body");
  panel.replaceChildren();
  if (status) {
    panel.append(el("p", "muted", "Last check " + date(status.last_run_at, true) + ". Checks run hourly."));
    const messages = new Set();
    if (status.llm?.state !== "ok" && text(status.llm?.message)) messages.add(text(status.llm.message));
    for (const notice of list(status.notices)) {
      // The service message includes the reset time when the notice may not.
      if (status.llm?.state === "daily_quota" && status.llm.message && /daily (AI )?quota/i.test(text(notice.text))) continue;
      if (text(notice.text)) messages.add(text(notice.text));
    }
    if (status.youtube?.state !== "ok" && status.youtube?.message) messages.add(text(status.youtube.message));
    const issues = health(status);
    if (issues.includes("Updates stalled")) messages.add("No run in at least three hours. New videos may be missing.");
    if (!messages.size && issues.length) messages.add(issues.join(" · "));
    for (const message of messages) panel.append(el("p", issues.length ? "notice warning" : "notice", message));
  } else {
    panel.append(el("p", "notice", "The last run could not be verified. The saved video list loads separately."));
  }

  if (state.updated) {
    const videos = state.videos;
    const complete = videos.filter(ready).length;
    const failed = videos.filter(summaryFailed).length;
    const queued = videos.length - complete - failed;
    panel.append(el("h3", "", "AI summaries"),
      el("p", "", complete + " ready · " + queued + " queued · " + failed + " failed"),
      el("p", "muted", "List saved " + date(state.updated, true)));
    const missing = videos.filter(v => !ready(v) && v.status_reason === "no_api_key").length;
    if (missing && status?.llm?.state !== "no_api_key") {
      panel.append(el("p", "notice", "An AI key was missing when " + count(missing, "video") + (missing === 1 ? " was" : " were") + " last checked."));
    }
    if (text(status?.llm?.model)) panel.append(el("p", "muted", "Model at last check · " + text(status.llm.model)));
  }

  const channels = list(status?.channels);
  if (!channels.length) return;
  panel.append(el("h3", "", count(channels.length, "channel")));
  const rows = el("ul", "channels");
  for (const channel of channels) {
    const row = el("li");
    const ok = channel.state === "ok";
    const source = channel.source === "api" ? "API" : "RSS";
    const additions = Number.isInteger(channel.new_videos) ? " · " + channel.new_videos + " new" : "";
    const info = el("span", ok ? "muted" : "failed", ok ? source + additions : "Check failed");
    row.append(el("span", "", text(channel.name)), info);
    if (!ok && text(channel.message)) row.append(el("small", "", text(channel.message)));
    rows.append(row);
  }
  panel.append(rows);
}

// Initial, empty and recovery states
function message(title, copy, label, action) {
  const box = el("section", "message");
  const mascot = el("img");
  mascot.src = "./signal.svg";
  mascot.alt = "";
  box.append(mascot, el("h2", "", title), el("p", "", copy));
  if (action) box.append(button(label, "primary", action));
  // A missing feed should never lock a reader out of removing their own information.
  if (!state.videos.length && read("profile") && typeof deleteProfile === "function") {
    const remove = button("Delete profile", "delete", deleteProfile);
    remove.id = "forget-profile";
    box.append(remove);
  }
  $("feed").replaceChildren(box);
  $("announcement").textContent = title;
}

function showEmpty(filtered) {
  if (filtered) {
    message("No matching videos", "Try another search or remove your filters.", "Clear filters", resetFilters);
  } else if (state.view === "saved") {
    message("No saved videos yet", "Use the bookmark beside a video to keep it on this device.", "Browse videos", showAll);
  } else {
    message("No summaries yet", "You can still read the channel descriptions and open videos on YouTube.", "Browse videos", showAll);
  }
}

function showAll() {
  document.querySelector('[data-view="all"]').focus();
  changeView("all");
}

function loading() {
  $("status").disabled = true;
  $("health").textContent = "Checking for updates";
  $("feed").setAttribute("aria-busy", "true");
  $("feed").replaceChildren(el("p", "loading", "Loading videos"));
  for (let i = 0; i < 3; i++) {
    const row = el("div", "skeleton");
    row.setAttribute("aria-hidden", "true");
    row.append(el("span"), el("span"), el("span"), el("span"));
    $("feed").append(row);
  }
}

// Why a data file could not be used: "offline" when no answer came, "broken" when the
// server answered with something else than usable JSON. The console gets the details.
const problems = {};

async function json(name) {
  delete problems[name];
  try {
    const result = await fetch("./data/" + name + ".json", {
      cache: "no-store", signal: AbortSignal.timeout?.(10000)
    });
    if (!result.ok) throw new Error("HTTP " + result.status);
    return await result.json();
  } catch (error) {
    // fetch fails with a TypeError when the network is down and with a TimeoutError after
    // ten seconds. Every other failure came from an answer: a missing file or bad JSON.
    const offline = error instanceof TypeError || ["TimeoutError", "AbortError"].includes(error.name);
    problems[name] = offline ? "offline" : "broken";
    console.warn("Dev Tech Digest: " + name + ".json could not be loaded.", error);
    return null;
  }
}

async function load() {
  loading();
  // The two optional files should never hold up the actual video list.
  const run = json("status");
  const brief = json("daily");
  state.run = run;
  state.statusChecked = Date.now();
  const videos = await json("videos");
  state.videos = list(videos?.videos).filter(v => text(v.id) && text(v.title));
  run.then(status => {
    if (state.run !== run) return; // A retry already started.
    state.status = status?.schema_version === 1 ? status : null;
    updateStatus();
  });
  $("feed").setAttribute("aria-busy", "false");
  if (!Array.isArray(videos?.videos) || videos.schema_version !== 1 ||
      (videos.videos.length && !state.videos.length)) {
    if (videos) {
      problems.videos = "broken";
      console.warn("Dev Tech Digest: videos.json does not have the expected shape (schema version 1).");
    }
    const copy = problems.videos === "offline" ? "Check your connection and try again." :
      "The video list is missing or damaged. Try again in a few minutes.";
    message("The digest could not load", copy, "Try again", reload);
    return;
  }
  state.updated = text(videos.updated_at);
  state.listTime = publicationTime(videos.updated_at);
  state.avatars = channelPictures(videos.channels);
  if (!state.videos.length) {
    message("No videos yet", "The digest checks channels hourly. New uploads will appear here.", "Check again", reload);
    return;
  }
  for (const v of state.videos) {
    preparePublication(v);
    v.search = searchText(v);
  }
  state.videos.sort((a, b) => (b.publishedTime || 0) - (a.publishedTime || 0));
  prepareFilters();
  prepareProfile();
  $("focus-mode").hidden = false;
  document.querySelector(".toolbar").hidden = false;
  filterFeed();
  refreshAges();
  brief.then(data => {
    renderDaily(data);
    $("daily").hidden = !state.daily || !state.showBrief || Boolean(state.focus);
  });
}

// "Try again" and "Check again". Loading replaces the button that had the focus, so a
// keyboard reader would be left at the top of the page. Put the focus on the new button
// or, when the list loaded, on the first video title.
async function reload() {
  await load();
  if (document.activeElement && document.activeElement !== document.body) return; // the reader moved on
  ($("feed").querySelector(".message button") || $("feed").querySelector("h2 a"))?.focus();
}

function bindControls() {
  bindDiscovery();
  bindPlayer();
  bindPaste();
  $("focus-mode").addEventListener("click", () => startFocus(true));
  $("exit-focus").addEventListener("click", exitFocus);

  $("theme").addEventListener("click", () => {
    state.theme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    store("theme", state.theme);
    applyTheme();
  });
  systemTheme.addEventListener("change", applyTheme);
  $("status").addEventListener("click", () => {
    renderReport();
    $("report").showModal();
  });
  $("close").addEventListener("click", () => $("report").close());
  $("report").addEventListener("click", event => {
    if (event.target === $("report")) $("report").close();
  });
}

// The deferred files define these. One of them can fail to arrive (a dropped request, a
// content blocker, an old cached copy next to new files), and then the page would wait forever.
const required = ["bindDiscovery", "prepareFilters", "filterFeed", "updateCounts", "changeView", "resetFilters",
  "choose", "metrics", "renderDaily", "bindPlayer", "validTime", "keyPoints", "pointList", "momentButton",
  "localMatches", "prepareProfile", "deleteProfile", "forget", "startFocus", "exitFocus", "bindPaste"];

function incomplete() {
  const missing = required.filter(name => typeof window[name] !== "function");
  if (!missing.length) return false;
  console.warn("Dev Tech Digest: part of the page did not load.", missing);
  $("feed").setAttribute("aria-busy", "false");
  $("health").textContent = "Status unavailable";
  $("status").classList.add("warning");
  message("The digest could not load", "The page did not load completely. Check your connection and try again.",
    "Try again", () => location.reload());
  return true;
}

document.addEventListener("DOMContentLoaded", () => {
  applyTheme();
  if (incomplete()) return;
  // Focus mode lasts for one page load. Earlier versions stored it, so remove what they left.
  forget("focus");
  // A control that cannot be set up must not keep the list from loading.
  try {
    bindControls();
  } catch (error) {
    console.warn("Dev Tech Digest: a control could not be set up.", error);
  }
  load();
  setInterval(() => {
    refreshAges();
    if ($("status").disabled) return; // still loading
    updateStatus();
    refreshStatus();
  }, MINUTE);
  document.addEventListener("visibilitychange", refreshAges);
  document.addEventListener("visibilitychange", refreshStatus);
});
