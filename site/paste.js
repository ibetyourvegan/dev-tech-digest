"use strict";

const PASTE_MINUTES = 40;
const PASTE_WAIT = 4 * MINUTE;
const PASTE_KEY = "digest.paste";
const isVideoID = value => typeof value === "string" && /^[\w-]{11}$/.test(value);

function pastedID(input) {
  const value = input.trim();
  if (isVideoID(value)) return value;
  if (!value || /[\s\\]/.test(value)) return "";
  try {
    const url = new URL(/^https?:\/\//i.test(value) ? value : "https://" + value);
    if (url.username || url.password || url.port) return "";
    const host = url.hostname.replace(/^www\./, "");
    const path = url.pathname.replace(/\/$/, "");
    const youtubeHost = ["youtube.com", "m.youtube.com", "music.youtube.com"].includes(host);
    let id;
    if (host === "youtu.be") id = path.slice(1);
    else if (youtubeHost && path === "/watch") {
      const ids = url.searchParams.getAll("v");
      if (ids.length === 1) id = ids[0];
    } else if (youtubeHost || (host === "youtube-nocookie.com" && path.startsWith("/embed/"))) {
      id = path.match(/^\/(?:shorts|live|embed)\/([^/]+)$/)?.[1];
    }
    return isVideoID(id) ? id : "";
  } catch {
    return "";
  }
}

// Never take a destination, a precomputed age or a different video's ID from an answer.
function singleVideo(source, id) {
  if (!isVideoID(id) || source?.id !== id) return null;
  const duration = source.duration_seconds;
  const video = {
    ...source, url: "https://www.youtube.com/watch?v=" + id,
    title: text(source.title) || "YouTube video " + id,
    channel_name: text(source.channel_name) || "Unknown channel",
    duration_seconds: Number.isSafeInteger(duration) && duration > 0 ? duration : null
  };
  preparePublication(video);
  if (ready(video)) {
    const end = video.summary.coverage?.end_seconds;
    const cut = Number.isSafeInteger(end) && end > 0;
    // A point outside the part watched can still be read, but cannot start a preview.
    const points = list(video.summary.key_points).map(point =>
      cut && Number.isSafeInteger(point.t) && point.t >= end ? { text: point.text } : point);
    video.summary = { ...video.summary, key_points: points, coverage: cut ? { end_seconds: end } : null };
  }
  return video;
}

// Keep one unfinished request in this tab. The pasted address never goes into storage.
function rememberPaste(job) {
  try {
    if (job) sessionStorage.setItem(PASTE_KEY, JSON.stringify(job));
    else sessionStorage.removeItem(PASTE_KEY);
    return true;
  } catch {
    return false;
  }
}

function unfinishedPaste() {
  try {
    const job = JSON.parse(sessionStorage.getItem(PASTE_KEY));
    if (isVideoID(job?.id) && Number.isSafeInteger(job.since) && Number.isSafeInteger(job.next) &&
        job.since <= Date.now() && Date.now() - job.since < DAY && job.next >= job.since) {
      return { id: job.id, since: job.since, next: job.next };
    }
  } catch { /* A blocked store should not prevent a new request. */ }
  return null;
}

function pasteFailure(data) {
  const reasons = {
    not_found: "Video not found", live: "Live or upcoming video", unavailable: "Video unavailable",
    busy: "The AI service is busy", quota: "AI quota reached", not_configured: "Summaries unavailable",
    start_failed: "Could not start the summary", daily_limit: "Daily limit reached",
    bad_request: "Check the link", unknown: "No summary found", error: "Could not summarize this video"
  };
  const reason = text(data.reason);
  const title = Object.hasOwn(reasons, reason) ? reasons[reason] : "Summary unavailable";
  const message = text(data.message) || "Try another public YouTube video or check back later.";
  let hint = "";
  if (data.state === "limit") {
    hint = publicationTime(data.resets_at) > Date.now() ? "Resets " + date(data.resets_at, true) + "." :
      "The allowance resets at midnight US Pacific time.";
  } else if (reason === "not_found" || reason === "unavailable") {
    hint = "Check the link or try another public video.";
  } else if (["busy", "error"].includes(reason) && Number.isSafeInteger(data.retry_after_seconds) &&
      data.retry_after_seconds > 0 && data.retry_after_seconds <= 86400) {
    hint = "Try again after " + new Date(Date.now() + data.retry_after_seconds * 1000)
      .toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit", second: "2-digit", timeZoneName: "short" }) + ".";
  }
  return [title, message, hint];
}

function bindPaste() {
  const launch = $("paste-url");
  if (!api || !launch || !$("paste")) return;
  const dialog = $("paste");
  const field = $("video-url");
  const submit = $("summarize");
  const result = $("paste-result");
  const status = $("paste-status");
  let pending = unfinishedPaste(); // ID and timing survive a pause.
  let active = null; // Only the current visit to the dialog owns timers and requests.
  let shown = "";
  let changeLink = false;

  $("paste-limit").textContent = "For longer videos, we cover only the first " + PASTE_MINUTES + " minutes.";
  launch.hidden = false;
  updateLauncher();

  function updateLauncher() {
    launch.querySelector("span").textContent = pending ? "Resume" : "Paste URL";
    launch.querySelector("use").setAttribute("href", "./icons.svg#" + (pending ? "clock" : "link"));
    launch.title = pending ? "Resume your video summary" : "Summarize a YouTube video";
  }

  function action(label, disabled = false) {
    submit.querySelector("span").textContent = label;
    // Keep keyboard focus here while the answer arrives.
    submit.setAttribute("aria-disabled", String(disabled));
    $("clear-url").hidden = !field.value;
  }

  function notice(title, message, hint) {
    const box = el("div", "paste-note");
    const heading = el("h3", "", title);
    heading.prepend(icon("info"));
    box.append(heading, el("p", "", message));
    if (hint) box.append(el("p", "muted", hint));
    replaceResult(box);
    status.textContent = (title + ". " + message + " " + (hint || "")).trim();
  }

  function replaceResult(...nodes) {
    // The reader may have tabbed to Back to digest just as the answer arrived.
    if (result.contains(document.activeElement)) submit.focus({ preventScroll: true });
    result.replaceChildren(...nodes);
  }

  function stop(keep = false) {
    if (active) {
      clearTimeout(active.poll);
      clearTimeout(active.timeout);
      clearInterval(active.tick);
      clearTimeout(active.deadline);
      active.controller.abort();
      active = null;
    }
    if (!keep && pending) {
      pending = null;
      rememberPaste(null);
    }
    updateLauncher();
  }

  function clearResult() {
    shown = "";
    changeLink = false;
    field.removeAttribute("aria-invalid");
    status.textContent = "";
    result.replaceChildren();
    action("Summarize");
  }

  function pause() {
    stop(true);
    field.value = "";
    clearResult();
  }

  function restore() {
    field.value = "https://youtu.be/" + pending.id;
    action("Check status");
    notice("Checking paused", "Check for your previous summary without starting a new one.",
      "Clear the link to forget this request.");
  }

  launch.addEventListener("click", () => {
    if (active) stop(true);
    if (pending) restore();
    else clearResult();
    dialog.showModal();
    if (pending) submit.focus();
    dialog.scrollTop = 0;
  });
  $("close-paste").addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", event => {
    if (event.target === dialog) dialog.close();
  });
  dialog.addEventListener("close", () => {
    if (!dialog.open) pause();
  });
  window.addEventListener("pagehide", () => {
    if (dialog.open) dialog.close();
    pause();
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden && active) {
      stop(true);
      restore();
    }
  });

  function clearLink() {
    stop();
    field.value = "";
    clearResult();
    field.focus();
  }
  $("clear-url").addEventListener("click", clearLink);
  field.addEventListener("input", () => {
    if (!field.value) return clearLink();
    const id = pastedID(field.value);
    if (id && (id === active?.id || id === shown)) return;
    if (active) stop(true);
    clearResult();
    if (pending?.id === id) restore();
  });

  function showVideo(video, local) {
    const row = card(video, true);
    const label = local ? "Already in the digest" : "Your summary";
    const heading = el("h3", "paste-ready", label);
    heading.prepend(icon("check"));
    stop();
    shown = video.id;
    action("Summarize", true);
    replaceResult(heading, row);
    refreshAges();
    const note = ready(video) ? coverageNote(video) : "";
    status.textContent = label + ". " + video.title + (note ? ". " + note : "");
  }

  function waiting(job, stored) {
    const box = el("div", "paste-note waiting");
    const line = el("div", "paste-line");
    const title = el("h3");
    const timer = el("span", "elapsed");
    const digits = el("span");
    timer.append(icon("clock"), digits);
    timer.setAttribute("aria-hidden", "true");
    const detail = el("p");
    const later = button("Back to digest", "text-button", () => dialog.close());
    later.append(icon("next"));
    line.append(title, timer);
    box.append(line, detail, el("p", "muted", stored ?
      "Closing pauses checks. Choose Resume in the toolbar to check again." :
      "Choose Resume to check again. Keep the link, as this tab cannot remember it after a reload."), later);
    result.replaceChildren(box);
    action("Summarize", true);

    function paint() {
      const seconds = Math.max(0, Math.floor((Date.now() - job.since) / 1000));
      digits.textContent = clock(seconds);
      let label = "Preparing summary";
      let copy = "Short videos usually take 40 to 90 seconds. Longer ones can take about 3 minutes.";
      if (job.starting) {
        label = "Requesting summary";
        copy = "Waiting for confirmation. Short videos usually take 40 to 90 seconds.";
      } else if (seconds >= 180) {
        label = "Still waiting";
        copy = "This is taking longer than usual. We’ll stop checking at 4 minutes.";
      } else if (seconds >= 90) {
        label = "Still preparing";
        copy = "Longer videos can take about 3 minutes. We’ll keep checking for you.";
      }
      if (title.textContent !== label) title.textContent = label;
      if (detail.textContent !== copy) detail.textContent = copy;
      // Avoid announcing a wait for a cached result. The clock stays outside the live region.
      if (seconds >= 1 && !status.textContent) status.textContent = "Waiting for your video summary. " + copy;
    }
    paint();
    job.tick = setInterval(paint, 1000);
  }

  function timedOut() {
    stop(true);
    action("Check status");
    notice("No answer after 4 minutes", "We stopped checking. The summary may still arrive.",
      "Check status later or paste a different link.");
  }

  function schedule(job) {
    const delay = Math.max(0, pending.next - Date.now());
    if (delay < PASTE_WAIT) job.poll = setTimeout(() => request(job), delay);
  }

  // The service can know about an upload newer than this tab's snapshot.
  async function findInDigest(job) {
    let data;
    try {
      const response = await fetch("./data/videos.json", { cache: "no-store", signal: job.controller.signal });
      if (response.ok) data = await response.json();
    } catch { /* A missing snapshot cannot be recovered by polling the summary service. */ }
    if (job !== active || !dialog.open) return;
    const entry = data?.schema_version === 1 && list(data.videos).find(v => v.id === job.id);
    if (entry) return showVideo(singleVideo(entry, job.id), true);
    stop();
    action("Try again");
    notice("Newer digest available", "This video is in the digest, but this copy does not have it yet. Reload the page in a few minutes.");
  }

  function fetchSummary(job) {
    const options = { credentials: "omit", redirect: "error", cache: "no-store", signal: job.controller.signal };
    const url = api + "/api/summarize";
    if (!job.starting) return fetch(url + "?id=" + job.id, options);
    return fetch(url, { ...options, method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: job.id }) });
  }

  function failed(data) {
    stop();
    // An immediate retry cannot fix a live stream or refill a daily allowance.
    changeLink = ["limit", "invalid"].includes(data.state) ||
      ["not_found", "unavailable", "live", "quota", "not_configured"].includes(data.reason);
    action(changeLink ? "New link" : data.state === "unknown" ? "Summarize" : "Try again");
    notice(...pasteFailure(data));
  }

  function waitForNextCheck(job, seconds) {
    if (!Number.isFinite(seconds) || seconds <= 0) throw new Error();
    const next = Date.now() + Math.max(1000, Math.ceil(seconds * 1000));
    if (!Number.isSafeInteger(next)) throw new Error();
    job.starting = false;
    pending.next = next;
    rememberPaste(pending);
    schedule(job);
  }

  async function request(job) {
    if (active !== job || !dialog.open) return;
    if (Date.now() - job.since >= PASTE_WAIT) return timedOut();
    job.timeout = setTimeout(() => job.controller.abort(), 30000);
    try {
      const response = await fetchSummary(job);
      const data = await response.json();
      if (active !== job || !dialog.open) return;
      if (Date.now() - job.since >= PASTE_WAIT) return timedOut();
      if (data?.id !== undefined && data.id !== job.id) throw new Error();
      if (data?.ok === false && ["failed", "invalid", "unknown", "limit", "unavailable"].includes(data.state)) {
        return failed(data);
      }
      if (data?.ok !== true || data.id !== job.id) throw new Error();
      if (response.status === 202 && data.state === "pending") {
        return waitForNextCheck(job, data.poll_after_seconds);
      }
      if (response.status !== 200) throw new Error();
      if (data.state === "in_digest") return await findInDigest(job);
      const video = data.state === "done" && singleVideo(data.video, job.id);
      if (!video || !ready(video)) throw new Error();
      showVideo(video, false);
    } catch {
      if (job !== active) return;
      stop(true);
      action("Check status");
      notice("Summary unavailable", "We couldn’t get an answer from the service. Check your connection and try again.",
        "Check status to see if the summary arrived.");
    } finally {
      clearTimeout(job.timeout);
    }
  }

  $("paste-form").addEventListener("submit", event => {
    event.preventDefault();
    if (!dialog.open) return;
    if (changeLink) return clearLink();
    const id = pastedID(field.value);
    if (id && (active?.id === id || shown === id)) return;
    stop(true);
    clearResult();
    if (!id) {
      field.setAttribute("aria-invalid", "true");
      field.focus();
      notice("Enter a YouTube video", "Paste a link to one video or its 11-character ID. Channel and playlist links won’t work.");
      return;
    }
    field.value = "https://youtu.be/" + id;
    submit.focus({ preventScroll: true });
    const local = state.videos.find(v => v.id === id);
    if (local) return showVideo(singleVideo(local, id), true);

    const starting = id !== pending?.id;
    const now = Date.now();
    if (starting) pending = { id, since: now, next: now + 5000 };
    // A visitor can explicitly check for a late result. A GET never starts another run.
    if (now - pending.since >= PASTE_WAIT) {
      pending.since = now;
      pending.next = Math.max(now, pending.next);
    }
    const job = { id, since: pending.since, starting, controller: new AbortController() };
    active = job;
    waiting(job, rememberPaste(pending));
    job.deadline = setTimeout(timedOut, PASTE_WAIT - (now - job.since));
    if (starting) request(job);
    else schedule(job);
  });
}
