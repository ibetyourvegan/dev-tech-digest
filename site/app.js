"use strict";

const $ = id => document.getElementById(id);
const topics = ["AI models", "AI coding tools", "MCP", "Frameworks", "Dev tooling", "Other"];
const params = new URLSearchParams(location.search);
const systemTheme = matchMedia("(prefers-color-scheme: dark)");
const state = {
  videos: [], status: null, updated: "", daily: null,
  rows: new Map(),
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
  if (!/^[\w-]{11}$/.test(video.id) || video.url !== address) return "";
  return Number.isSafeInteger(seconds) && seconds >= 0 ? address + "&t=" + seconds + "s" : address;
}

function thumbnailURL(value) {
  try {
    const url = new URL(value);
    if (url.protocol === "https:" && url.hostname.endsWith(".ytimg.com") &&
        !url.username && !url.password && !url.port) return url.href;
  } catch { /* Leave the artwork in place when the URL is missing or malformed. */ }
  return "";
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

// Feed controls. Counts refer to the current search, topic and channel.
function setOptions(select, items, selected) {
  select.length = 1;
  for (const [value, label] of items) {
    const option = el("option", "", label);
    option.value = value;
    select.append(option);
  }
  if (items.has(selected)) select.value = selected;
  select.disabled = !items.size;
}

function prepareFilters() {
  const available = topics.filter(name => state.videos.some(v => v.summary?.topic === name));
  const channels = new Map(state.videos.map(v => [text(v.channel_id), text(v.channel_name)]));
  const sorted = [...channels].sort((a, b) => a[1].localeCompare(b[1]));
  setOptions($("channel"), new Map(sorted), params.get("channel"));
  setOptions($("topic"), new Map(available.map(name => [name, name])), params.get("topic"));
  $("query").value = (params.get("q") || "").slice(0, 120);
}

function searchText(video) {
  const summary = video.summary || {};
  const fields = [video.title, video.channel_name, summary.tldr, summary.topic, summary.watch_if,
    ...list(summary.tools), ...list(summary.key_points).map(point => point.text)];
  if (!ready(video)) fields.push(text(video.description).replace(/https?:\/\/\S+/g, " "));
  return fields.map(text).join(" ").toLowerCase();
}

function shareFilters(query, topic, channel) {
  // Avoid adding a history entry for every search. Saved IDs stay on the device.
  const url = new URLSearchParams();
  if (query) url.set("q", query);
  if (topic) url.set("topic", topic);
  if (channel) url.set("channel", channel);
  if (state.view === "ready") url.set("view", "ready");
  const path = location.pathname + (url.size ? "?" + url : "");
  if (path === location.pathname + location.search) return;
  try {
    history.replaceState(null, "", path);
  } catch { /* The list still works if the browser limits history writes. */ }
}

function filterFeed() {
  const topic = $("topic").value;
  const channel = $("channel").value;
  const query = $("query").value.trim();
  const words = query.toLowerCase().split(/\s+/);
  const matching = state.videos.filter(v =>
    (!topic || v.summary?.topic === topic) &&
    (!channel || v.channel_id === channel) &&
    (!query || words.every(word => v.search.includes(word)))
  );
  const groups = {
    all: matching,
    ready: matching.filter(ready),
    saved: matching.filter(v => state.saved.has(v.id))
  };
  const shown = groups[state.view];
  const filtered = Boolean(query || channel || topic);

  for (const tab of document.querySelectorAll("[data-view]")) {
    const name = tab.dataset.view;
    tab.setAttribute("aria-pressed", String(state.view === name));
    const total = groups[name].length;
    $(name + "-count").textContent = name === "saved" && !total ? "" : total;
  }

  // The line above the list shows the result count for a filtered list, or where bookmarks
  // are kept for the saved list. An empty list has its own message, so there the line only
  // stays to name a selected topic or channel (on a phone the two menus are folded away).
  const contextNeeded = shown.length ? filtered || state.view === "saved" : Boolean(topic || channel);
  $("context").hidden = !contextNeeded;
  const labels = [count(shown.length, "result"), topic, channel && $("channel").selectedOptions[0].textContent];
  $("results").textContent = filtered ? labels.filter(Boolean).join(" · ") :
    (state.temporary ? "Saved in this tab only" : "Saved on this device while videos remain in the digest");
  $("clear").hidden = !filtered || !shown.length;
  $("filters").classList.toggle("active", Boolean(topic || channel));
  $("announcement").textContent = count(shown.length, "video");

  shareFilters(query, topic, channel);
  state.showBrief = !filtered && state.view === "all";
  $("daily").hidden = !state.daily || !state.showBrief;
  // Reuse each row across searches so images and open details survive filtering.
  for (const video of shown) {
    if (!state.rows.has(video)) state.rows.set(video, card(video));
  }
  $("feed").replaceChildren(...shown.map(video => state.rows.get(video)));
  if (!shown.length) showEmpty(filtered);
}

function changeView(view) {
  clearTimeout(state.searchDelay);
  state.view = view;
  filterFeed();
  // Move to the first result only when the reader has scrolled past the header.
  const top = document.querySelector(".masthead").offsetHeight;
  if (window.scrollY > top) window.scrollTo(0, top);
}

function resetFilters() {
  $("query").value = $("topic").value = $("channel").value = "";
  $("query").focus();
  changeView(state.view);
}

function bookmark(video) {
  const save = button("", "icon-button save", toggle);
  save.append(icon("bookmark"));
  // The name stays the same and aria-pressed carries the state, so a screen reader does not
  // hear the state twice. The tooltip says what a click does.
  save.setAttribute("aria-label", "Save for later, " + text(video.title));
  function update() {
    const saved = state.saved.has(video.id);
    save.setAttribute("aria-pressed", String(saved));
    save.title = saved ? "Remove from saved" : "Save for later";
  }
  function toggle() {
    const remove = state.saved.has(video.id);
    if (remove) state.saved.delete(video.id);
    else state.saved.add(video.id);
    update();
    state.temporary = !store("saved", [...state.saved].join(","));
    if (state.view === "saved") {
      const index = [...document.querySelectorAll(".save")].indexOf(save);
      filterFeed();
      const others = document.querySelectorAll(".save");
      (others[index] || others[index - 1] || document.querySelector('[data-view="saved"]')).focus();
    } else {
      const total = Number($("saved-count").textContent) + (remove ? -1 : 1);
      $("saved-count").textContent = total || "";
    }
    $("announcement").textContent = remove ? "Removed from saved" :
      (state.temporary ? "Saved for this tab only" : "Saved on this device");
  }
  update();
  return save;
}

// Video rows
function thumbnail(video, url) {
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
    image.loading = "lazy";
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

function meta(video) {
  const group = el("div", "meta");
  const name = text(video.channel_name);
  const avatar = el("span", "avatar", [...name][0]?.toUpperCase());
  avatar.setAttribute("aria-hidden", "true");
  const published = el("time", "", date(video.published_at));
  published.dateTime = text(video.published_at);
  published.title = date(video.published_at, true);
  if (new Date(published.dateTime).getFullYear() === new Date().getFullYear()) {
    const [day, year] = published.textContent.split(", ");
    published.replaceChildren(day, el("span", "year", ", " + year));
  }
  group.append(avatar, el("span", "channel", name), published);
  if (ready(video)) {
    const topic = text(video.summary.topic);
    if (topics.includes(topic)) group.append(el("span", "tag topic-" + topics.indexOf(topic), topic));
  } else {
    const failed = summaryFailed(video);
    const tag = el("span", failed ? "tag failed" : "tag queued", failed ? "Summary failed" : "Summary queued");
    tag.prepend(icon(failed ? "info" : "clock"));
    group.append(tag);
  }
  return group;
}

function card(video) {
  const url = youtube(video);
  const article = el("article", "video");
  // Keep each channel's avatar and fallback art consistent across filter changes.
  const seed = [...text(video.channel_id)].reduce((sum, ch) => sum + ch.charCodeAt(0), 0);
  article.dataset.color = seed % 7;
  const title = el("h2");
  title.append(link(url, text(video.title)));
  article.append(thumbnail(video, url), meta(video), bookmark(video), title);
  const body = el("div", "body");
  if (ready(video)) renderSummary(body, video);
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

function renderSummary(body, video) {
  const s = video.summary;
  const notes = [];
  if (video.summary_mode === "description") notes.push("Based on the description only");
  if (Number.isSafeInteger(s.coverage?.end_seconds)) {
    const end = s.coverage.end_seconds;
    notes.push("Covers only the first " + (end % 60 ? clock(end) : count(end / 60, "minute")));
  }
  if (notes.length) body.append(el("p", "caution", notes.join(" · ")));
  body.append(el("p", "excerpt", text(s.tldr)));

  const points = list(s.key_points).filter(point => text(point.text));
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
  actions.append(details);
  const tools = list(s.tools).map(text).filter(Boolean);
  if (tools.length) actions.append(toolList(tools));
  body.append(actions);
}

function pointList(video, points) {
  const items = el("ul", "points");
  for (const point of points) {
    const li = el("li");
    if (Number.isSafeInteger(point.t) && point.t >= 0 && youtube(video)) {
      const at = link(youtube(video, point.t), clock(point.t), "timestamp");
      at.setAttribute("aria-label", "Watch from " + clock(point.t));
      li.append(at);
    } else {
      li.append(el("span", "bullet", "•"));
    }
    li.append(el("span", "", text(point.text)));
    items.append(li);
  }
  return items;
}

function toolList(tools) {
  const group = el("div", "tools");
  group.setAttribute("role", "group");
  group.setAttribute("aria-label", "Tools mentioned");
  for (const name of tools) {
    const tool = button(name, "tool", () => {
      $("query").value = name;
      $("query").focus();
      changeView(state.view);
    });
    tool.title = "Search for " + name;
    group.append(tool);
  }
  if (tools.length > 3) {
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

function renderDaily(data) {
  // The pipeline writes the brief for the newest day that has at least two summaries, which
  // can be a day behind the newest video. Days come newest first: show the first one whose
  // videos are on the page (the two files can come from different runs).
  const days = new Set(state.videos.map(video => text(video.published_at).slice(0, 10)));
  const entry = list(data?.days).find(item => text(item.date) && days.has(item.date) && text(item.headline));
  state.daily = entry;
  if (!entry) return;
  const details = disclosure("", "spark");
  const heading = el("span", "daily-title", text(entry.headline));
  heading.prepend(el("strong", "", "Daily brief"));
  details.querySelector("summary").insertBefore(heading, details.querySelector(".down"));
  const bullets = el("ul");
  for (const point of list(entry.bullets)) bullets.append(el("li", "", text(point)));
  details.append(bullets);
  const dayLabel = new Date(entry.date + "T00:00:00Z").toLocaleDateString("en-US", {
    month: "short", day: "numeric", year: "numeric", timeZone: "UTC"
  });
  const total = Number.isInteger(entry.video_count) ? " · " + count(entry.video_count, "video") : "";
  details.append(el("p", "muted", dayLabel + " UTC" + total));
  $("daily").replaceChildren(details);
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
    for (const message of messages) panel.append(el("p", "notice", message));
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
  if (!state.videos.length) {
    message("No videos yet", "The digest checks channels hourly. New uploads will appear here.", "Check again", reload);
    return;
  }
  state.videos.sort((a, b) => Date.parse(text(b.published_at)) - Date.parse(text(a.published_at)));
  for (const v of state.videos) v.search = searchText(v);
  prepareFilters();
  document.querySelector(".toolbar").hidden = false;
  filterFeed();
  brief.then(data => {
    renderDaily(data);
    $("daily").hidden = !state.daily || !state.showBrief;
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
  for (const tab of document.querySelectorAll("[data-view]")) {
    tab.addEventListener("click", () => changeView(tab.dataset.view));
  }
  $("query").addEventListener("input", () => {
    clearTimeout(state.searchDelay);
    state.searchDelay = setTimeout(() => changeView(state.view), 120);
  });
  for (const id of ["topic", "channel"]) {
    $(id).addEventListener("change", () => changeView(state.view));
  }
  $("clear").addEventListener("click", resetFilters);
  $("filters").addEventListener("click", () => {
    const toggle = $("filters");
    toggle.setAttribute("aria-expanded", String(toggle.getAttribute("aria-expanded") !== "true"));
  });
  document.addEventListener("keydown", event => {
    if (event.key !== "/" || event.altKey || event.ctrlKey || event.metaKey || $("report").open) return;
    if (event.target.matches("input, select") || !state.videos.length) return;
    event.preventDefault();
    $("query").focus();
  });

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

document.addEventListener("DOMContentLoaded", () => {
  applyTheme();
  bindControls();
  load();
  setInterval(() => {
    if ($("status").disabled) return; // still loading
    updateStatus();
    refreshStatus();
  }, 60000);
  document.addEventListener("visibilitychange", refreshStatus);
});
