"use strict";

// Local matches always have a visible reason. A saved interest carries more
// weight than a word in the bio, and a topic or tool beats a passing mention.
function localMatches(videos, profile) {
  if (!profile) return [];
  const candidates = videos.filter(ready);
  const common = new Set(`about ai also and any are build building can developer developers
    development engineer engineers for from get have how into interested just learn
    learning like looking manage more moving need new not now only other prefer
    run running see short software some that the their this time use using video
    videos vs want watch what when which with work working write writing you your`.split(/\s+/));

  // Match whole words while keeping names like C++, C#, .NET and Node.js intact.
  function tokens(value) {
    return text(value).match(/\.?[\p{L}\d]+(?:\.[\p{L}\d]+)*(?:\+\+|#)?/gu) || [];
  }

  function phrase(value) {
    const words = tokens(value).join(" ").toLowerCase()
      .replace(/\bvs code\b/g, "visual studio code")
      .replace(/\b(agent|model|tool|server|framework|benchmark|llm)s\b/g, "$1")
      .replace(/\blocally\b/g, "local");
    return " " + words + " ";
  }

  function labels(video) {
    return [video.summary.topic, ...list(video.summary.tools)].map(text).filter(Boolean);
  }

  const names = new Map();
  for (const video of candidates) {
    for (const name of labels(video)) names.set(phrase(name), name);
  }
  const terms = [];
  function add(label, weight) {
    const key = phrase(label);
    if (!key.trim() || key.length > 42 || terms.some(term => term.key.includes(key))) return;
    terms.push({ key, weight, label: names.get(key) || text(label) });
  }

  for (const name of list(profile.interests)) add(name, 3);
  // Recognize "Claude Code" before its individual words so unrelated code
  // tutorials do not fill the list.
  const bio = phrase(profile.profile);
  for (const key of [...names.keys()].sort((a, b) => b.length - a.length)) {
    if (bio.includes(key) && !common.has(key.trim())) add(names.get(key), 2);
  }
  for (const word of tokens(profile.profile)) {
    if (word.length < 3 && !/^(Go|C#|[A-Z]{2})$/.test(word)) continue;
    if (common.has(word.toLowerCase()) || !/\p{L}/u.test(word)) continue;
    add(word, /^[A-Z]{3,}$/.test(word) ? 2 : 1);
  }
  // AI is too common in this feed to outweigh a more specific interest.
  if (!terms.length && bio.includes(" ai ")) add("AI", 1);
  if (!terms.length) return [];

  function bestPoint(video, points) {
    const ranked = points.map(point => {
      const line = phrase(point.text);
      const hits = terms.filter(term => line.includes(term.key));
      return { point, score: hits.reduce((sum, term) => sum + term.weight, 0) };
    }).filter(hit => hit.score).sort((a, b) => b.score - a.score);
    const timed = ranked.find(hit => validTime(video, hit.point.t));
    return (timed || ranked[0])?.point || null;
  }

  function rank(video) {
    const summary = video.summary;
    const points = list(summary.key_points);
    const tags = labels(video).map(phrase);
    const title = phrase(video.title);
    const copy = [summary.tldr, summary.watch_if, ...points.map(point => point.text)].map(phrase);
    const hits = [];
    for (const { key, label, weight } of terms) {
      let strength = 0;
      if (tags.includes(key)) strength = 6;
      else if (tags.some(tag => tag.includes(key))) strength = 3;
      if (title.includes(key)) strength += 4;
      if (!strength && copy.some(line => line.includes(key))) strength = 1;
      if (strength) hits.push({ label, score: strength * weight });
    }
    hits.sort((a, b) => b.score - a.score);
    return {
      video,
      terms: hits.slice(0, 3).map(hit => hit.label),
      score: hits.reduce((sum, hit) => sum + hit.score, 0),
      point: bestPoint(video, points)
    };
  }

  return candidates.map(rank).filter(match => match.score)
    .sort((a, b) => b.score - a.score || Date.parse(b.video.published_at) - Date.parse(a.video.published_at))
    .slice(0, 5).map(({ video, terms, point }) => ({ video, terms, point }));
}
