"use strict";

// Saving a profile and sending it to the briefing service are separate actions.
const api = document.querySelector('meta[name="digest-api"]')?.content.trim().replace(/\/+$/, "");
const privacy = "Your profile stays on this device. We send it, your interests and up to 20 saved video IDs only when you request an AI briefing. The service keeps the answer for up to 24 hours.";
const fallback = "The briefing service is unavailable. Try again later.";

function storedObject(key) {
  try {
    return JSON.parse(read(key));
  } catch {
    return null;
  }
}

function forget(key) {
  try {
    localStorage.removeItem("digest." + key);
    return true;
  } catch {
    return false;
  }
}

function usableAnswer(answer) {
  return answer?.ok === true && text(answer.headline) && Array.isArray(answer.picks) &&
    answer.picks.length <= 3 && answer.picks.every(pick => typeof pick?.id === "string" &&
      text(pick.why) && Array.isArray(pick.moments)) &&
    Number.isFinite(Date.parse(text(answer.data_as_of))) && Number.isFinite(Date.parse(text(answer.generated_at)));
}

function prepareProfile() {
  const saved = storedObject("profile");
  const bio = text(saved?.profile);
  if (!bio || bio.length > 400) return;
  const interests = list(saved.interests).map(text).filter(name => name && name.length <= 40).slice(0, 12);
  state.profile = { profile: bio, interests };
  const last = storedObject("briefing");
  if (api && usableAnswer(last)) state.answer = last;
}

// Do not let a response in another tab undo a profile change or deletion.
window.addEventListener("storage", event => {
  if (event.key !== "digest.profile" && event.key !== null) return;
  if (!state.videos.length) return;
  stopRequest();
  state.profile = state.answer = state.problem = null;
  state.privateTab = state.unsavedAnswer = false;
  prepareProfile();
  if (state.focus) startFocus(false);
  else if (state.view === "personal") renderPersonal();
});

function aboutField(form) {
  const label = el("label", "", "About you");
  const counter = el("span", "muted");
  label.htmlFor = "bio";
  label.append(counter);
  const bio = el("textarea");
  bio.id = "bio";
  bio.required = true;
  bio.maxLength = 400;
  bio.rows = 3;
  bio.value = state.profile?.profile || "";
  bio.spellcheck = false;
  bio.placeholder = "I build Python backends and run models locally. I have 15 minutes between meetings.";
  bio.setAttribute("aria-describedby", "privacy");
  function measure() {
    counter.textContent = bio.value.length + " / 400";
    bio.setCustomValidity(bio.value.trim() ? "" : "Tell us a little about your work.");
  }
  measure();
  bio.addEventListener("input", measure);
  form.append(label, bio);
  return bio;
}

function interestField(form) {
  const interests = el("input");
  interests.id = "interests";
  interests.placeholder = "Python, MCP, local models";
  interests.value = state.profile?.interests.join(", ") || "";
  interests.spellcheck = false;
  const tags = el("label", "", "Interests");
  tags.htmlFor = interests.id;
  tags.append(el("span", "muted", "Optional"));
  const hint = el("p", "muted", "Separate up to 12 topics or tools with commas. Use up to 40 characters each.");
  hint.id = "interest-hint";
  interests.setAttribute("aria-describedby", hint.id);
  const choices = el("div", "choices");
  function values() {
    return [...new Set(interests.value.split(",").map(text).filter(Boolean))];
  }
  function mark() {
    const names = values();
    interests.setCustomValidity(names.length > 12 || names.some(name => name.length > 40) ? hint.textContent : "");
    for (const choice of choices.children) {
      const active = names.some(name => name.toLowerCase() === choice.textContent.toLowerCase());
      choice.setAttribute("aria-pressed", active);
      choice.disabled = !active && names.length >= 12;
    }
  }
  for (const kind of ["topic", "tool"]) {
    const items = state.keywords.filter(k => k.kind === kind && k.name.length <= 40 && !k.name.includes(","));
    for (const { name } of items.slice(0, 3)) {
      const choice = button(name, "", () => {
        const updated = values().filter(v => v.toLowerCase() !== name.toLowerCase());
        if (choice.getAttribute("aria-pressed") !== "true") updated.push(name);
        interests.value = updated.join(", ");
        mark();
      });
      choices.append(choice);
    }
  }
  interests.addEventListener("input", mark);
  mark();
  form.append(tags, interests, hint, choices);
  return values;
}

function deleteProfile() {
  stopRequest();
  state.profile = state.answer = state.problem = null;
  const removed = forget("profile");
  const cleared = forget("briefing");
  const result = el("p", "notice", removed && cleared ? "Profile and briefing deleted. Your bookmarks are unchanged." :
    "Cleared in this tab. Storage is blocked, so we could not verify deletion on the device.");
  result.setAttribute("role", "status");
  if (state.videos.length) {
    renderPersonal(true);
    $("feed").querySelector(".profile-form > p").replaceWith(result);
  } else {
    $("forget-profile").replaceWith(result);
    $("feed").querySelector(".primary").focus();
  }
}

function profileForm() {
  const editing = Boolean(state.profile);
  const form = el("form", "profile-form");
  form.autocomplete = "off";
  form.append(el("h2", "", editing ? "Edit your profile" : "What are you working on?"),
    el("p", "", "Get up to five matches on this device."));
  const bio = aboutField(form);
  const readInterests = interestField(form);
  const note = el("p", "privacy", api ? privacy : "Your profile and matches stay on this device.");
  note.id = "privacy";
  note.prepend(icon("lock"));
  const actions = el("div", "profile-actions");
  const save = el("button", "primary", "Save profile");
  save.type = "submit";
  actions.append(save);
  if (editing) {
    actions.append(button("Cancel", "text-button", () => renderPersonal(true)),
      button("Delete profile", "delete", deleteProfile));
  }
  form.append(note, actions);
  form.addEventListener("submit", event => {
    event.preventDefault();
    stopRequest();
    const profile = { profile: text(bio.value), interests: readInterests() };
    if (JSON.stringify(profile) !== JSON.stringify(state.profile)) {
      state.answer = null;
      state.unsavedAnswer = false;
      forget("briefing");
    }
    state.problem = null;
    state.profile = profile;
    state.privateTab = !store("profile", JSON.stringify(profile));
    renderPersonal(true);
  });
  return form;
}

function renderPersonal(moveFocus = false, editing = false) {
  const area = el("section", "personal");
  $("feed").replaceChildren(area);
  if (editing || !state.profile) {
    area.append(profileForm());
    if (moveFocus) {
      $("bio").focus();
      area.scrollIntoView({ block: "start" });
    }
    return;
  }
  const header = el("div", "personal-heading");
  const manage = button("Edit profile", "text-button", () => renderPersonal(true, true));
  manage.prepend(icon("user"));
  header.append(el("h2", "", api ? "Your briefing" : "For you"), manage);
  area.append(header);
  if (state.privateTab) {
    area.append(el("p", "notice", "Storage is unavailable. Your changes will last for this tab only."));
  }
  if (api) {
    const briefing = el("div");
    briefing.id = "briefing";
    area.append(briefing);
    renderBriefing();
  }
  const matches = localMatches(state.videos, state.profile);
  area.append(el("h3", "match-title", "On-device matches"),
    el("p", "muted", matches.length ? "Ranked by topic, tool and keyword matches from your profile." :
      "No matching summaries yet. Try adding a tool or topic to your profile."));
  for (const { video, terms, point } of matches) {
    const row = card(video);
    row.querySelector(".meta").append(el("span", "matched", "Matches " + terms.join(" · ")));
    if (validTime(video, point?.t)) {
      const points = keyPoints(video);
      row.querySelector(".quick-play")?.replaceWith(momentButton(video, point, points, "quick-play"));
    }
    area.append(row);
  }
  if (moveFocus) {
    const title = header.querySelector("h2");
    title.tabIndex = -1;
    title.focus();
    window.scrollTo(0, document.querySelector(".masthead").offsetHeight);
  }
}

// The API and page can be one run apart. Never play a moment from a different
// summary revision, even if an old answer still refers to a current video ID.
// "complete" is false when a moment the answer gave no longer matches the summary.
function currentPicks(answer) {
  const picks = [];
  for (const item of list(answer?.picks)) {
    const video = state.videos.find(v => v.id === item.id && ready(v));
    if (!video) continue;
    const points = keyPoints(video);
    const given = list(item.moments).slice(0, 3);
    const moments = given.map(moment =>
      points.find(p => p.t === moment.t && text(p.text) === text(moment.text))).filter(Boolean);
    // Moments arrive in key point order. Show them in time order, untimed ones last.
    const at = moment => Number.isFinite(moment.t) ? moment.t : Infinity;
    moments.sort((a, b) => at(a) - at(b));
    picks.push({ video, moments, why: text(item.why), complete: moments.length === given.length });
  }
  return picks;
}

function answerPanel(answer) {
  const content = el("div", "answer");
  const stamp = (answer.cached ? "Cached briefing" : "AI briefing") + " · " + date(answer.generated_at, true);
  content.append(el("p", "muted", stamp));
  // Every run refreshes view counts and the list date, so only a lost pick or moment makes an answer outdated.
  const picks = currentPicks(answer);
  if (picks.length < answer.picks.length || picks.some(pick => !pick.complete)) {
    content.append(el("p", "caution", "Newer digest available. These picks use data from " +
      date(answer.data_as_of, true) + "."));
  }
  content.append(el("h3", "", text(answer.headline)));
  if (picks.length < answer.picks.length) {
    content.append(el("p", "notice", "A pick is no longer available in this digest."));
  }
  for (const { video, moments, why } of picks) {
    const pick = el("section", "pick");
    const reason = el("div", "pick-reason");
    const title = el("h4");
    title.append(link(youtube(video), text(video.title)));
    reason.append(bookmark(video), el("p", "pick-meta", [text(video.channel_name), video.duration_seconds && clock(video.duration_seconds)]
      .filter(Boolean).join(" · ")), title, el("p", "", why));
    if (coverageNote(video)) reason.append(el("p", "caution", coverageNote(video)));
    pick.append(reason);
    if (moments.length) pick.append(pointList(video, moments));
    content.append(pick);
  }
  if (text(answer.skip)) {
    const skip = el("p", "skip-note", text(answer.skip));
    skip.prepend(el("strong", "", "Safe to skip  "));
    content.append(skip);
  }
  return content;
}

function renderBriefing() {
  const box = $("briefing");
  if (!box) return;
  const focused = box.contains(document.activeElement);
  box.replaceChildren();
  if (state.request) {
    box.append(el("h3", "", "Preparing your briefing…"),
      el("p", "", "This can take 20 seconds. You can keep browsing the digest."));
    const cancel = button("Cancel", "text-button", () => {
      stopRequest();
      renderBriefing();
    });
    box.append(cancel);
  } else {
    if (state.problem) {
      const titles = {
        bad_request: "Check your profile", quota: "Daily limit reached", busy: "The model is busy"
      };
      box.append(el("h3", "", titles[state.problem.reason] || "Briefing unavailable"), el("p", "", state.problem.message));
    } else if (state.answer) {
      box.append(answerPanel(state.answer));
    } else {
      box.append(el("h3", "", "Which minutes are worth your time?"),
        el("p", "", "Get up to three picks with reasons and key moments."));
    }
    const row = el("div", "request-row");
    if (state.problem?.reason === "bad_request") {
      row.append(button("Review profile", "text-button", () => renderPersonal(true, true)));
    } else {
      const label = state.problem ? "Try again" : state.answer ? "Refresh briefing" : "Get AI briefing";
      const action = button(label, state.answer || state.problem ? "text-button" : "primary", requestBriefing);
      action.prepend(icon("spark"));
      row.append(action, el("span", "muted", "Sends your profile, interests and up to 20 saved video IDs."));
    }
    box.append(row);
    if (state.unsavedAnswer && !state.problem) {
      box.append(el("p", "muted", "This briefing is available in this tab only."));
    }
  }
  // Only restore keyboard focus if the reader was still here when the request finished.
  if (focused) {
    const heading = box.querySelector("h3");
    heading.tabIndex = -1;
    heading.focus();
    window.scrollTo(0, document.querySelector(".masthead").offsetHeight);
  }
}

function stopRequest() {
  state.request?.abort();
  state.request = null;
}

function requestBody() {
  const data = { ...state.profile, interests: [...state.profile.interests],
    saved: [...state.saved].reverse().filter(id => /^[\w-]{11}$/.test(id)).slice(0, 20) };
  // Limits in characters do not guarantee a 2 KB JSON body with multibyte text.
  const encoder = new TextEncoder();
  while (encoder.encode(JSON.stringify(data)).length > 2048) {
    if (data.saved.length) data.saved.pop();
    else if (data.interests.length) data.interests.pop();
    else return null;
  }
  return JSON.stringify(data);
}

async function requestBriefing() {
  if (!api || state.request || !state.profile) return;
  const request = new AbortController();
  state.request = request;
  state.problem = null;
  renderBriefing();
  $("announcement").textContent = "Preparing your briefing. This can take 20 seconds.";
  const timeout = setTimeout(() => request.abort(), 30000);
  try {
    const body = requestBody();
    if (!body) {
      state.problem = { reason: "bad_request", message: "Please shorten your profile to fit the request." };
      return;
    }
    const response = await fetch(api + "/api/briefing", {
      method: "POST", credentials: "omit", redirect: "error", signal: request.signal,
      headers: { "Content-Type": "application/json" }, body
    });
    const data = await response.json();
    if (state.request !== request) return;
    if (response.ok && usableAnswer(data)) {
      state.answer = data;
      const sameProfile = read("profile") === JSON.stringify(state.profile);
      state.unsavedAnswer = state.privateTab || !sameProfile || !store("briefing", JSON.stringify(data));
    } else if (data?.ok === false && ["quota", "bad_request", "busy", "unavailable"].includes(data.reason)) {
      state.problem = { reason: data.reason, message: text(data.message) || fallback };
    } else state.problem = { message: fallback };
  } catch {
    if (state.request === request) state.problem = { message: fallback };
  } finally {
    clearTimeout(timeout);
    if (state.request === request) {
      state.request = null;
      renderBriefing();
      if (!state.focus) $("announcement").textContent = state.problem?.message || "Your briefing is ready in For you.";
    }
  }
}
