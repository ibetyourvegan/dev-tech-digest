"use strict";

// Keep the vocabulary anchored to the videos, so every option is a real tag or tool.
function vocabulary(videos) {
  const index = new Map();
  function add(kind, name) {
    const key = kind + name.toLowerCase();
    if (!index.has(key)) index.set(key, { kind, name, total: 0 });
    index.get(key).total++;
  }
  for (const video of videos.filter(ready)) {
    const topic = text(video.summary.topic);
    if (topics.includes(topic)) add("topic", topic);
    const tools = list(video.summary.tools).map(text).filter(Boolean);
    for (const tool of new Set(tools)) add("tool", tool);
  }
  return [...index.values()].sort((a, b) => b.total - a.total || a.name.localeCompare(b.name));
}

function prepareFilters() {
  state.keywords = vocabulary(state.videos);
  for (const kind of ["topic", "tool"]) {
    const group = $(kind);
    const entries = state.keywords.filter(item => item.kind === kind);
    state[kind] = entries.find(item => item.name === params.get(kind))?.name || "";
    group.previousElementSibling.hidden = !entries.length;
    for (const { name, total } of entries.slice(0, 6)) {
      const choice = button(name, "", () => {
        choose(kind, state[kind] === name ? "" : name);
        $("filters").focus();
      });
      choice.dataset.name = name;
      choice.append(el("span", "", total));
      group.append(choice);
    }
  }

  const channels = new Map(state.videos.map(v => [text(v.channel_id), text(v.channel_name)]));
  for (const [id, name] of [...channels].sort((a, b) => a[1].localeCompare(b[1]))) {
    $("channel").append(new Option(name, id));
  }
  if (channels.has(params.get("channel"))) $("channel").value = params.get("channel");
  $("query").value = (params.get("q") || "").slice(0, 120);
  state.day = state.videos.some(v => dayOf(v) === params.get("day")) ? params.get("day") : "";
  prepareSort();
}

function shareFilters() {
  // Search links never include the reader's profile, bookmarks or viewing preferences.
  const url = new URLSearchParams();
  if ($("query").value.trim()) url.set("q", $("query").value.trim());
  for (const key of ["topic", "tool", "day"]) if (state[key]) url.set(key, state[key]);
  if ($("channel").value) url.set("channel", $("channel").value);
  if (state.view === "ready") url.set("view", "ready");
  const path = location.pathname + (url.size ? "?" + url : "");
  if (path === location.pathname + location.search) return;
  try {
    history.replaceState(null, "", path);
  } catch { /* The list still works if the browser limits history writes. */ }
}

function matchesFilters(video) {
  if (state.topic && video.summary?.topic !== state.topic) return false;
  if (state.tool && !list(video.summary?.tools).some(t => text(t).toLowerCase() === state.tool.toLowerCase())) return false;
  if (state.day && dayOf(video) !== state.day) return false;
  if ($("channel").value && video.channel_id !== $("channel").value) return false;
  return state.words.every(word => video.search.includes(word));
}

function updateCounts() {
  $("all-count").textContent = state.groups.all.length;
  $("ready-count").textContent = state.groups.ready.length;
  $("saved-count").textContent = state.groups.all.filter(v => state.saved.has(v.id)).length || "";
}

function feedContext(total, filtered) {
  const channel = $("channel");
  $("context").hidden = state.view === "personal" || (!filtered && (state.view !== "saved" || !total));
  $("clear").hidden = !filtered || !total;
  $("filters").classList.toggle("active", Boolean(state.topic || state.tool || channel.value));
  for (const kind of ["topic", "tool"]) {
    for (const item of $(kind).children) {
      item.setAttribute("aria-pressed", state[kind] === item.dataset.name);
    }
  }
  const results = $("results");
  results.textContent = filtered ? count(total, "result") :
    (state.temporary ? "Saved in this tab only" : "Saved on this device while videos remain in the digest");
  const labels = {
    topic: state.topic, tool: state.tool, day: state.day && dayLabel(state.day) + " UTC",
    channel: channel.value && channel.selectedOptions[0].textContent
  };
  for (const [key, name] of Object.entries(labels)) {
    if (!name) continue;
    const chip = button(name, "remove", () => {
      if (key === "channel") channel.value = "";
      else state[key] = "";
      resetSearchFocus();
      changeView(state.view);
    });
    chip.setAttribute("aria-label", name + ", remove filter");
    chip.append(icon("close"));
    results.append(chip);
  }
}

function filterFeed() {
  const personal = state.view === "personal";
  state.words = $("query").value.toLowerCase().split(/\s+/).filter(Boolean);
  const matching = state.videos.filter(matchesFilters);
  state.groups = {
    all: matching, ready: matching.filter(ready),
    saved: matching.filter(v => state.saved.has(v.id))
  };
  const filtered = Boolean(state.words.length || state.topic || state.tool || state.day || $("channel").value);
  const shown = personal ? [] : ordered(state.groups[state.view]);
  state.shown = shown;
  for (const tab of document.querySelectorAll("[data-view]")) {
    tab.setAttribute("aria-pressed", String(state.view === tab.dataset.view));
  }
  $("focus-mode").disabled = !shown.length && !personal;
  updateCounts();
  feedContext(shown.length, filtered);
  document.querySelector("search").hidden = personal;
  state.showBrief = !filtered && state.view === "all";
  $("daily").hidden = !state.daily || !state.showBrief;
  $("sort-info").hidden = personal || !shown.length || state.order !== "rising";
  shareFilters();
  if (personal) {
    renderPersonal();
    return;
  }
  $("announcement").textContent = count(shown.length, "video");
  // Keep expanded key points, tool lists and thumbnails intact through a sort or search.
  for (const video of shown) {
    if (!state.rows.has(video)) state.rows.set(video, card(video));
    updateBookmark(state.rows.get(video).querySelector(".save"), video);
  }
  $("feed").replaceChildren(...shown.map(video => state.rows.get(video)));
  if (!shown.length) showEmpty(filtered);
}

function changeView(view) {
  clearTimeout(state.searchDelay);
  state.view = view;
  filterFeed();
  const top = document.querySelector(".masthead").offsetHeight;
  if (window.scrollY > top) window.scrollTo(0, top);
}

function resetSearchFocus() {
  $("query").focus({ preventScroll: true });
  hideSuggestions();
}

function resetFilters() {
  $("query").value = $("channel").value = state.topic = state.tool = state.day = "";
  resetSearchFocus();
  changeView(state.view);
}

function choose(kind, name) {
  if (state.view === "personal") {
    $("query").value = $("channel").value = state.topic = state.tool = state.day = "";
    document.querySelector("search").hidden = false;
    state.view = "all";
  }
  state[kind] = name;
  hideFilters();
  resetSearchFocus();
  changeView(state.view);
}

// A listbox keeps focus (and the mobile keyboard) in the search field while navigating.
function hideSuggestions() {
  $("suggestions").hidden = true;
  $("query").setAttribute("aria-expanded", "false");
  $("query").removeAttribute("aria-activedescendant");
}

function suggest() {
  const term = $("query").value.trim().toLowerCase();
  const menu = $("suggestions");
  menu.replaceChildren();
  hideSuggestions();
  for (const kind of ["topic", "tool"]) {
    const matches = state.keywords.filter(item => item.kind === kind &&
      item.name.toLowerCase().includes(term));
    const prefix = item => item.name.toLowerCase().startsWith(term);
    matches.sort((a, b) => Number(prefix(b)) - Number(prefix(a)));
    for (const item of matches.slice(0, term ? 5 : 4)) {
      const option = el("div", "suggestion");
      option.id = "suggestion-" + menu.childElementCount;
      option.setAttribute("role", "option");
      option.setAttribute("aria-selected", "false");
      option.append(el("span", "", item.name), el("small", "", kind === "topic" ? "Topic" : "Tool"),
        el("span", "count", item.total));
      option.prepend(kind === "topic" ? el("span", "dot topic-" + topics.indexOf(item.name)) : el("span", "hash", "#"));
      option.firstElementChild.setAttribute("aria-hidden", "true");
      option.addEventListener("mousedown", event => event.preventDefault());
      option.addEventListener("click", () => {
        $("query").value = "";
        choose(kind, item.name);
      });
      menu.append(option);
    }
  }
  if (menu.childElementCount) {
    menu.hidden = false;
    $("query").setAttribute("aria-expanded", "true");
  }
}

function navigateSuggestions(event) {
  if (event.isComposing) return;
  const menu = $("suggestions");
  const key = event.key;
  const current = menu.querySelector('[aria-selected="true"]');
  if (key === "Enter") {
    event.preventDefault();
    if (!menu.hidden && current) current.click();
    else {
      hideSuggestions();
      changeView(state.view);
    }
  } else if (key === "Escape" && !menu.hidden) {
    event.preventDefault();
    hideSuggestions();
  } else if (key === "ArrowDown" || key === "ArrowUp") {
    event.preventDefault();
    if (menu.hidden) suggest();
    if (menu.hidden) return;
    const next = key === "ArrowDown" ? current?.nextElementSibling || menu.firstElementChild :
      current?.previousElementSibling || menu.lastElementChild;
    current?.setAttribute("aria-selected", "false");
    next.setAttribute("aria-selected", "true");
    $("query").setAttribute("aria-activedescendant", next.id);
    next.scrollIntoView({ block: "nearest" });
  }
}

function hideFilters() {
  $("filters").setAttribute("aria-expanded", "false");
  $("options").hidden = true;
}

function bindDiscovery() {
  for (const tab of document.querySelectorAll("[data-view]")) {
    tab.addEventListener("click", () => changeView(tab.dataset.view));
  }
  const query = $("query");
  // The sort label changes the remaining space, especially on narrow phones.
  const resize = new ResizeObserver(() => {
    query.placeholder = query.clientWidth < 150 ? "Search" : "Search topics or tools";
  });
  resize.observe(query);
  query.addEventListener("input", () => {
    suggest();
    clearTimeout(state.searchDelay);
    state.searchDelay = setTimeout(() => changeView(state.view), 120);
  });
  query.addEventListener("focus", suggest);
  query.addEventListener("click", suggest);
  query.addEventListener("keydown", navigateSuggestions);
  $("channel").addEventListener("change", () => {
    hideFilters();
    $("filters").focus();
    changeView(state.view);
  });
  $("clear").addEventListener("click", resetFilters);
  $("filters").addEventListener("click", () => {
    if (!$("options").hidden) return hideFilters();
    $("options").hidden = false;
    $("filters").setAttribute("aria-expanded", "true");
  });
  $("order").addEventListener("change", () => {
    selectOrder();
    store("sort", state.order);
    changeView(state.view);
  });
  function dismiss(event) {
    if (!event.target.closest(".lookup")) hideSuggestions();
    if (!event.target.closest("#options, #filters")) hideFilters();
  }
  document.addEventListener("pointerdown", dismiss);
  document.addEventListener("focusin", dismiss);
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && !$("options").hidden) {
      hideFilters();
      $("filters").focus();
      return;
    }
    if (event.key !== "/" || event.altKey || event.ctrlKey || event.metaKey || state.focus) return;
    if (event.target.closest("input, textarea, select, dialog") || !state.videos.length) return;
    event.preventDefault();
    if (state.view === "personal") changeView("all");
    query.focus();
  });
}

// A zero is a measurement. Missing (including hidden likes or comments) sorts last.
const orders = { views: "Most viewed", likes: "Most liked", comments: "Most comments", rising: "Rising" };

function metric(video, key) {
  const amount = video.stats?.[key === "rising" ? "views" : key];
  if (!Number.isSafeInteger(amount) || amount < 0) return null;
  if (key !== "rising") return amount;
  const hours = (state.sortedAt - Date.parse(text(video.published_at))) / 3600000;
  return Number.isFinite(hours) ? amount / Math.max(1, hours) : null;
}

function prepareSort() {
  state.sortedAt = Date.now();
  const select = $("order");
  for (const [key, label] of Object.entries(orders)) {
    if (state.videos.some(v => metric(v, key) !== null)) select.append(new Option(label, key));
  }
  select.parentElement.hidden = select.length < 2;
  select.value = read("sort") || "newest";
  if (!select.value) select.value = "newest";
  $("sort-info").textContent = "Rising ranks by average views per hour since publication, counting at least one hour.";
  selectOrder();
}

function selectOrder() {
  state.sortedAt = Date.now();
  state.order = $("order").value;
  $("order-name").textContent = $("order").selectedOptions[0].text;
  $("order").parentElement.classList.toggle("active", state.order !== "newest");
  for (const [video, row] of state.rows) {
    row.querySelector(".metrics")?.remove();
    const group = metrics(video);
    if (group) row.querySelector(".media").append(group);
  }
}

function ordered(videos) {
  if (state.order === "newest") return videos;
  // Stable sort preserves newest first for ties, including two missing values.
  const value = v => metric(v, state.order) ?? -1;
  return [...videos].sort((a, b) => value(b) - value(a));
}

const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });

function metrics(video) {
  const group = el("div", "metrics");
  const labels = [];
  for (const key of ["views", "likes", "comments", "rising"]) {
    const active = key === state.order;
    if (key === "rising" && !active) continue;
    const amount = metric(video, key);
    if (amount === null && !active) continue;
    const noun = key === "rising" ? "views per hour" : key;
    const full = amount === null ? noun + " unavailable" : Math.round(amount).toLocaleString("en-US") + " " + noun;
    labels.push(full);
    const value = amount === null ? "N/A" : compact.format(amount) + (key === "rising" ? "/h" : "");
    const item = el("span", active ? "selected" : "", value);
    item.prepend(icon(key));
    item.setAttribute("aria-hidden", "true");
    if (active) group.prepend(item);
    else group.append(item);
  }
  if (!labels.length) return null;
  if (text(video.stats?.as_of)) labels.push("Checked " + date(video.stats.as_of, true));
  group.title = labels.join(" · ");
  group.append(el("span", "sr", group.title));
  return group;
}

// The latest completed brief can cover yesterday. Date filters use the same UTC day.
const dayOf = video => text(video.published_at).slice(0, 10);

function dayLabel(day) {
  return new Date(day + "T00:00:00Z").toLocaleDateString("en-US", {
    month: "short", day: "numeric", timeZone: "UTC"
  });
}

function renderDaily(data) {
  const dates = new Set(state.videos.map(dayOf));
  const days = list(data?.days).filter(item => dates.has(item.date) && text(item.headline));
  state.daily = days[0];
  if (!state.daily) return;
  const details = el("details");
  const summary = el("summary");
  const mark = el("img");
  mark.alt = "";
  mark.src = "./sunrise.svg";
  const copy = el("span", "daily-title");
  const label = el("span", "edition");
  const headline = el("span");
  copy.append(label, headline);
  summary.append(mark, copy, icon("down"));
  const bullets = el("ul");
  const bar = el("div", "daily-actions");
  const show = button("", "text-button", () => {
    choose("day", state.daily.date);
    $("clear").focus();
  });
  bar.append(show);
  details.append(summary, bullets, bar);
  $("daily").replaceChildren(details);

  function display(entry) {
    state.daily = entry;
    const published = state.videos.filter(v => dayOf(v) === entry.date);
    const size = Number.isSafeInteger(entry.video_count) ? " · " + count(entry.video_count, "video") : "";
    label.replaceChildren(el("strong", "", "Daily brief"), dayLabel(entry.date) + " UTC" + size);
    headline.textContent = text(entry.headline);
    bullets.replaceChildren(...list(entry.bullets).map(text).filter(Boolean).map(t => el("li", "", t)));
    show.textContent = "View " + count(published.length, "upload") + " from " + dayLabel(entry.date);
    show.append(icon("next"));
  }
  display(days[0]);
  if (days.length > 1) {
    const picker = el("select");
    picker.setAttribute("aria-label", "Daily brief date in UTC");
    days.forEach(day => picker.append(new Option(dayLabel(day.date) + " UTC", day.date)));
    picker.addEventListener("change", () => display(days[picker.selectedIndex]));
    bar.append(picker);
  }
}
