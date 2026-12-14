"use strict";

// Take a fixed, finite selection. A late briefing cannot reorder a session in progress.
function focusQueue() {
  const personal = state.view === "personal";
  const pool = personal ? state.videos : state.shown;
  const preferPicks = personal || (state.showBrief && state.order === "newest");
  const matches = localMatches(pool, state.profile);
  const picks = state.problem ? [] : currentPicks(state.answer);
  const videos = preferPicks ? [...picks.map(p => p.video), ...matches.map(m => m.video)] : [];
  for (const video of pool) if (ready(video)) videos.push(video);
  if (!videos.length) videos.push(...pool);
  return [...new Set(videos)].slice(0, 5).map(video => {
    const pick = picks.find(p => p.video === video);
    const match = matches.find(m => m.video === video);
    const points = ready(video) ? keyPoints(video) : creatorChapters(video, text(video.description));
    const options = [...(pick?.moments || []), match?.point, ...points];
    const start = options.find(point => validTime(video, point?.t));
    return { video, points, start, why: pick?.why, terms: match?.terms };
  });
}

function startFocus(moveFocus) {
  clearTimeout(state.searchDelay);
  const items = focusQueue();
  if (!items.length) return;
  state.focus = { index: 0, items };
  document.documentElement.classList.add("focusing");
  $("exit-focus").hidden = false;
  $("focus-mode").setAttribute("aria-pressed", "true");
  $("daily").hidden = true;
  showStep(moveFocus);
}

function exitFocus() {
  state.focus = null;
  document.documentElement.classList.remove("focusing");
  $("exit-focus").hidden = true;
  $("focus-mode").setAttribute("aria-pressed", "false");
  filterFeed();
  window.scrollTo(0, 0);
  ($("focus-mode").disabled ? $("feed").querySelector("button") : $("focus-mode")).focus();
}

function showStep(moveFocus = true) {
  const { items, index } = state.focus;
  const size = items.length;
  const done = index === size;
  const area = el("section", "session");
  $("feed").replaceChildren(area);
  const progress = el("div", "progress");
  const step = done ? size + " of " + size + " complete" : "Video " + (index + 1) + " of " + size;
  progress.append(el("span", "", step));
  for (let n = 0; n < size; n++) progress.append(el("i", n <= index ? "filled" : ""));
  area.append(progress);
  if (done) {
    const saved = items.filter(item => state.saved.has(item.video.id)).length;
    const mark = el("img");
    mark.src = "./sunrise.svg";
    mark.alt = "";
    area.classList.add("complete");
    area.append(mark, el("h2", "", "You’re done."),
      el("p", "", "You reviewed " + count(size, "video") + ". " + saved + " saved for later."),
      button("Back to digest", "primary", exitFocus));
  } else {
    area.append(focusVideo(items[index]));
  }
  window.scrollTo(0, 0);
  if (moveFocus) {
    const title = area.querySelector("h2");
    title.tabIndex = -1;
    title.focus({ preventScroll: true });
  }
  $("announcement").textContent = step;
}

function advance(by) {
  state.focus.index += by;
  showStep();
}

function focusCover(video) {
  // An empty destination gives us the same checked photo without a second play target.
  const cover = thumbnail(video, "", "eager");
  if (!cover.querySelector(".photo")) return null;
  // The page's landscape holds the space while the photo loads or if it fails.
  const scene = document.querySelector(".masthead .landscape")?.cloneNode(true);
  if (scene) {
    scene.setAttribute("class", "placeholder");
    cover.querySelector(".placeholder").replaceWith(scene);
  }
  return cover;
}

function focusVideo({ video, points, start, why, terms }) {
  const box = el("article", "decision");
  const duration = video.duration_seconds;
  const time = duration ? clock(duration) + " total" : "Length unavailable";
  const heading = el("div", "decision-heading");
  heading.append(el("h2", "", text(video.title)), bookmark(video));
  box.append(heading, el("p", "muted", text(video.channel_name) + " · " + time));
  const controls = el("div", "decision-actions");
  const { index, items } = state.focus;
  const next = button(index === items.length - 1 ? "Finish" : "Next video", "text-button", () => advance(1));
  next.append(icon(index === items.length - 1 ? "check" : "next"));
  if (start) {
    const seconds = previewEnd(video, start.t, points) - start.t;
    const label = "Play " + seconds + "s from " + clock(start.t);
    const play = button(label, "primary", () => playMoment(video, start, points, play));
    play.setAttribute("aria-haspopup", "dialog");
    play.prepend(icon("play"));
    controls.append(play);
  } else if (youtube(video)) {
    const watch = link(youtube(video), "Watch on YouTube", "primary");
    watch.append(icon("out"));
    controls.append(watch);
  } else next.className = "primary";
  controls.append(next);
  box.append(controls);
  // Keep the decision above the picture even on a short screen.
  const cover = focusCover(video);
  if (cover) box.append(cover);
  if (ready(video)) {
    if (coverageNote(video)) box.append(el("p", "caution", coverageNote(video)));
    const copy = why || text(video.summary.tldr);
    const label = why ? "Why this one" : terms ? "Matches " + terms.join(" · ") : "In one sentence";
    box.append(el("h3", "", label), el("p", "", copy));
  } else {
    const condition = summaryFailed(video) ? "Summary failed" : "Summary queued";
    box.append(el("h3", "", condition), el("p", "", text(video.status_detail)));
  }
  if (start) box.append(el("h3", "", "At " + clock(start.t)), el("p", "", text(start.text)));
  else box.append(el("p", "muted", "No timestamps available for this video."));
  if (index > 0) {
    const back = button("Previous video", "text-button previous", () => advance(-1));
    back.prepend(icon("back"));
    box.append(back);
  }
  return box;
}
