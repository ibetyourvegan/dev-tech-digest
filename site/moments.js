"use strict";

function validTime(video, t) {
  return Boolean(youtube(video)) && Number.isSafeInteger(t) && t >= 0 &&
    (video.duration_seconds == null || t < video.duration_seconds);
}

function keyPoints(video) {
  const points = list(video.summary?.key_points).filter(point => text(point.text));
  // Summaries sometimes jump backwards in time. Keep untimed text in source order at the end.
  const at = point => validTime(video, point.t) ? point.t : Infinity;
  return points.sort((a, b) => at(a) - at(b));
}

function pointList(video, points) {
  const items = el("ul", "points");
  for (const point of points) {
    const li = el("li");
    if (validTime(video, point.t)) li.append(momentButton(video, point, points, "timestamp"));
    else li.append(el("span", "bullet", "•"));
    li.append(el("span", "", text(point.text)));
    items.append(li);
  }
  return items;
}

function momentButton(video, point, points, style) {
  const time = clock(point.t);
  const play = button(time, style, () => playMoment(video, point, points, play));
  if (style === "quick-play") play.prepend(el("span", "", "Play from"));
  play.prepend(icon("play"));
  play.setAttribute("aria-haspopup", "dialog");
  const name = style === "quick-play" ? "Play from " + time + " here, " + text(video.title) :
    time + ", play here, " + text(point.text);
  play.setAttribute("aria-label", name);
  play.title = "Preview here from " + time;
  return play;
}

// A key point gives us a start but no end. Offer a short preview, bounded by the
// next known moment or video end. No need for the external iframe API.
function previewEnd(video, start, points) {
  const later = points.map(p => p.t).filter(t => validTime(video, t) && t > start);
  return Math.min(start + 60, ...later, video.duration_seconds ?? Infinity);
}

function setFrame(video, point, points) {
  if (!validTime(video, point.t)) return;
  const start = point.t;
  const end = previewEnd(video, start, points);
  const frame = el("iframe");
  frame.title = text(video.title) + " at " + clock(start);
  // YouTube needs the embedding origin. Never send the search or filter URL.
  frame.referrerPolicy = "strict-origin-when-cross-origin";
  frame.allow = "autoplay; encrypted-media; picture-in-picture; fullscreen";
  frame.src = "https://www.youtube-nocookie.com/embed/" + video.id +
    "?start=" + start + "&end=" + end + "&autoplay=1&playsinline=1&rel=0";
  $("screen").replaceChildren(frame);
  // A cross-origin player can fail after load. The escape route is always visible.
  const full = link(youtube(video, start), "YouTube at " + clock(start), "watch-link");
  full.append(icon("out"));
  $("clip-bar").replaceChildren(el("span", "", (end - start) + "-second preview"), full);
}

function playMoment(video, point, points, trigger) {
  if (!validTime(video, point.t)) return;
  state.playerTrigger = trigger;
  $("player-title").textContent = text(video.title);
  const cues = $("cues");
  cues.replaceChildren();
  const timed = points.filter(p => validTime(video, p.t)).sort((a, b) => a.t - b.t);
  const list = state.focus ? [point] : timed;
  for (const item of list) {
    const jump = button("", "cue", () => {
      for (const other of cues.children) other.removeAttribute("aria-current");
      jump.setAttribute("aria-current", "true");
      setFrame(video, item, points);
    });
    if (item === point) jump.setAttribute("aria-current", "true");
    const time = el("span", "", clock(item.t));
    time.prepend(icon("play"));
    jump.append(time, text(item.text));
    cues.append(jump);
  }
  $("player").showModal();
  setFrame(video, point, points);
  $("player").scrollTop = 0;
  cues.querySelector('[aria-current]')?.scrollIntoView({ block: "nearest" });
  $("player").scrollTop = 0;
  $("stop").focus({ preventScroll: true });
}

function bindPlayer() {
  const dialog = $("player");
  $("stop").addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", event => {
    if (event.target === dialog) dialog.close();
  });
  dialog.addEventListener("close", () => {
    $("screen").replaceChildren();
    if (state.playerTrigger?.isConnected) state.playerTrigger.focus({ preventScroll: true });
    state.playerTrigger = null;
  });
}
