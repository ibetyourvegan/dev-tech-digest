/**
 * Checking the model's answer before any of it reaches the page.
 *
 * Same idea as clean_summary in the pipeline (digest/summarize/step.py): the response schema
 * helps, but it is not trusted. Here the rule is stricter, because the reader's own text is part
 * of the prompt, and a reader can try to dictate the answer through it.
 *
 * The model chooses and the server writes:
 *
 * - a pick must name a video the server offered; any other id is dropped;
 * - the "moments" on the page are copied from the server's data (time and text), so the model
 *   cannot invent a timestamp or a quote;
 * - the headline is written here from the picks. The model is not asked for one;
 * - the model writes one sentence per pick ("why") and one optional sentence ("skip"). Each is
 *   checked: no clock time, link or markup; one sentence only; it must mention the video (or the
 *   list) it is about; and it may not be mostly the reader's own words handed back;
 * - a "why" has one more check: it may not say more about another video of the list than about
 *   its own. The model copies an id and writes a sentence, and the two do not always match;
 * - a "why" that fails a check is replaced by a plain sentence written here from the data, so a
 *   good pick is not lost with it. A "skip" that fails is left out.
 *
 * What this does not promise: a sentence that passes every check is still the model's prose.
 * A reader can nudge its wording for themselves. The answer is stored under their own profile,
 * so it reaches nobody else.
 */

import type { DigestVideo, KeyPoint } from "./digest";
import { MAX_HEADLINE_CHARS, MAX_MOMENTS, MAX_PICKS, MAX_SKIP_CHARS, MAX_WHY_CHARS } from "./limits";
import { clip, isRecord, length, tidy } from "./text";

export interface Pick {
  id: string;
  why: string;
  moments: KeyPoint[];
}

export interface Briefing {
  headline: string;
  picks: Pick[];
  skip?: string;
}

/** The reader's own text, as far as the checks need it. */
export interface Reader {
  profile: string;
  interests: string[];
}

/** The answer cannot be used at all. The caller tries once more, then reports "busy". */
export class UnusableAnswer extends Error {}

/** A clock time ("3:45", "1:02:10"), a link or markup: things a sentence of the model may not hold. */
const NOT_PROSE = /\b\d{1,2}:\d{2}\b|https?:\/\/|www\.|[<>＜＞]|```/iu;

/** The end of one sentence followed by the start of another. */
const SECOND_SENTENCE = /[.!?]["')\]]*\s+["'(\[]*\p{Lu}/u;

/** A run of this many words in a row, found in the reader's text too, counts as copied. */
const COPIED_RUN = 3;

/** Words that say nothing about a video, so sharing one of them is not "mentioning" it. */
const COMMON_WORDS = new Set(
  (
    "about after again all also and any are because been before being both but can could does doing done each " +
    "every for from get had has have here how into its just like made make many more most much new not now one " +
    "only other our out over own same see should since some such than that the their them then there these they " +
    "this those through today too two use used uses using very via video videos want was were what when where " +
    "which while who why will with would you your"
  ).split(" "),
);

/**
 * Turn the raw answer into a briefing.
 *
 * `dropped` counts picks that were removed and `rewritten` counts reasons the server replaced,
 * both for the log. `flaws` names the check each replaced reason, or the left-out "skip", failed
 * ("why:other_video", "skip:copied"): the name only, never the sentence, which can hold the
 * reader's words. Throws UnusableAnswer when the answer has no list of picks, or when it named
 * videos and not one of them is ours: then there is nothing true to show.
 */
export function cleanBriefing(
  data: unknown,
  candidates: DigestVideo[],
  reader: Reader,
): { briefing: Briefing; dropped: number; rewritten: number; flaws: string[] } {
  if (!isRecord(data)) throw new UnusableAnswer("the answer is not a JSON object");
  if (!Array.isArray(data.picks)) throw new UnusableAnswer("the answer has no list of picks");

  const byId = new Map(candidates.map((video) => [video.id, video]));
  const anchors = new Map(candidates.map((video) => [video.id, anchorsOf([video])]));
  const said = new Set(wordsOf([reader.profile, ...reader.interests].join(" ")));
  const copied = copiedRuns(reader);
  const picks: Pick[] = [];
  const flaws: string[] = [];
  for (const raw of data.picks) {
    const video = isRecord(raw) && typeof raw.id === "string" ? byId.get(raw.id.trim()) : undefined;
    if (!video || !isRecord(raw) || picks.length === MAX_PICKS || picks.some((pick) => pick.id === video.id)) continue;
    const own = anchors.get(video.id) ?? new Set<string>();
    const others = [...anchors].filter(([id]) => id !== video.id).map(([, words]) => words);
    let why = tidy(raw.why);
    const flaw = flawOf(why, own, copied) ?? (aboutAnotherVideo(why, own, others, said) ? "other_video" : null);
    if (flaw) {
      why = writeWhy(video, reader);
      flaws.push(`why:${flaw}`);
    }
    picks.push({ id: video.id, why: clip(why, MAX_WHY_CHARS), moments: readMoments(raw.points, video) });
  }
  if (data.picks.length > 0 && picks.length === 0) {
    throw new UnusableAnswer("no pick names a video from the list");
  }

  const briefing: Briefing = { headline: writeHeadline(picks, byId, candidates.length), picks };
  const rewritten = flaws.length;
  const skip = tidy(data.skip);
  const skipFlaw = length(skip) > MAX_SKIP_CHARS ? "too_long" : flawOf(skip, anchorsOf(candidates), copied);
  if (!skipFlaw) briefing.skip = skip;
  else if (skip) flaws.push(`skip:${skipFlaw}`);

  return { briefing, dropped: data.picks.length - picks.length, rewritten, flaws };
}

/** The four checks every sentence of the model has to pass. Returns the name of the first one it fails. */
function flawOf(sentence: string, anchors: Set<string>, copied: Set<string>): string | null {
  if (!sentence) return "empty";
  if (NOT_PROSE.test(sentence)) return "not_prose";
  if (SECOND_SENTENCE.test(sentence)) return "two_sentences";
  const words = wordsOf(sentence);
  if (!words.some((word) => anchors.has(word))) return "off_topic";
  return mostlyCopied(words, copied) ? "copied" : null;
}

/**
 * True when a reason says more about another video of the list than about its own.
 *
 * A live test found one: the id of one video with a sentence about another. Counted are the words
 * the sentence shares with its own video, against the words it shares with one other video and
 * not with its own. Words the reader used do not count against it: repeating them is what a
 * reason is for.
 */
function aboutAnotherVideo(sentence: string, own: Set<string>, others: Set<string>[], said: Set<string>): boolean {
  const words = [...new Set(wordsOf(sentence))];
  const mine = words.filter((word) => own.has(word)).length;
  return others.some(
    (other) => words.filter((word) => other.has(word) && !own.has(word) && !said.has(word)).length > mine,
  );
}

/** Lower-case words: letters and digits, everything else separates them. */
function wordsOf(text: string): string[] {
  return text.normalize("NFKC").toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? [];
}

/** The words a sentence about these videos can be expected to share with them. */
function anchorsOf(videos: DigestVideo[]): Set<string> {
  const anchors = new Set<string>();
  for (const video of videos) {
    const texts = [video.title, video.channel, video.topic, video.tldr, ...video.tools];
    for (const text of [...texts, ...video.keyPoints.map((point) => point.text)]) {
      for (const word of wordsOf(text)) {
        if (word.length >= 3 && !COMMON_WORDS.has(word)) anchors.add(word);
      }
    }
  }
  return anchors;
}

/** Every run of COPIED_RUN words in the reader's profile and interests. */
function copiedRuns(reader: Reader): Set<string> {
  const runs = new Set<string>();
  for (const text of [reader.profile, ...reader.interests]) {
    const words = wordsOf(text);
    for (let start = 0; start + COPIED_RUN <= words.length; start += 1) {
      runs.add(words.slice(start, start + COPIED_RUN).join(" "));
    }
  }
  return runs;
}

/**
 * True when more than half of the words sit in runs copied from the reader.
 *
 * A good reason repeats a phrase of the reader ("as you run models locally ..."). A dictated
 * one is the reader's text and little else.
 */
function mostlyCopied(words: string[], copied: Set<string>): boolean {
  const marked = words.map(() => false);
  for (let start = 0; start + COPIED_RUN <= words.length; start += 1) {
    if (copied.has(words.slice(start, start + COPIED_RUN).join(" "))) marked.fill(true, start, start + COPIED_RUN);
  }
  return marked.filter(Boolean).length * 2 > words.length;
}

/** The reason the server writes when the model's own sentence failed a check. */
function writeWhy(video: DigestVideo, reader: Reader): string {
  const said = ` ${wordsOf([reader.profile, ...reader.interests].join(" . ")).join(" ")} `;
  const shared: string[] = [];
  for (const term of [...video.tools, video.topic]) {
    const words = wordsOf(term).join(" ");
    const known = shared.some((earlier) => wordsOf(earlier).join(" ") === words);
    if (words && !known && said.includes(` ${words} `) && shared.length < 3) shared.push(term);
  }
  if (shared.length === 0) return "Picked for your profile from the newest videos.";
  const last = shared.pop();
  return `Covers ${shared.length > 0 ? `${shared.join(", ")} and ${last}` : last}, which you mentioned.`;
}

/** The headline: how many videos fit, out of how many, and their topics. All from our own data. */
function writeHeadline(picks: Pick[], byId: Map<string, DigestVideo>, offered: number): string {
  if (picks.length === 0) {
    return offered === 1
      ? "The newest video does not fit your profile closely."
      : `None of the newest ${offered} videos fits your profile closely.`;
  }
  const topics = [...new Set(picks.map((pick) => byId.get(pick.id)?.topic ?? "").filter(Boolean))];
  const count = picks.length === 1 ? "1 video fits" : `${picks.length} videos fit`;
  const about = topics.length > 0 ? `: ${topics.join(", ")}` : "";
  return clip(`${count} your profile best, out of the newest ${offered}${about}.`, MAX_HEADLINE_CHARS);
}

/**
 * Key point numbers (counted from 1, as in the prompt) become copies of the server's key points,
 * in the order they come up in the video. Points without a time go last.
 */
function readMoments(points: unknown, video: DigestVideo): KeyPoint[] {
  const numbers = new Set<number>();
  for (const value of Array.isArray(points) ? points : []) {
    if (typeof value === "number" && Number.isInteger(value) && value >= 1 && value <= video.keyPoints.length) {
      numbers.add(value);
    }
  }
  const byTime = (a: KeyPoint, b: KeyPoint) => (a.t === null ? (b.t === null ? 0 : 1) : b.t === null ? -1 : a.t - b.t);
  return [...numbers]
    .slice(0, MAX_MOMENTS)
    .sort((a, b) => a - b) // the order of the summary, kept among points with the same time
    .map((number) => video.keyPoints[number - 1])
    .filter((point): point is KeyPoint => point !== undefined)
    .sort(byTime)
    .map((point) => ({ t: point.t, text: point.text }));
}

/**
 * Find the JSON value in what Workers AI returned.
 *
 * Two result shapes exist. Newer models answer like the OpenAI chat API
 * ({ choices: [{ message: { content } }] }), older ones with { response }, which in JSON mode
 * can already be a parsed object. Both are accepted, so the model stays a setting.
 */
export function extractAnswer(result: unknown): unknown {
  let content: unknown = result;
  if (isRecord(result)) {
    if ("response" in result) {
      content = result.response;
    } else if (Array.isArray(result.choices)) {
      const first: unknown = result.choices[0];
      content = isRecord(first) && isRecord(first.message) ? first.message.content : undefined;
    }
  }
  if (isRecord(content)) return content;
  if (typeof content !== "string") throw new UnusableAnswer("the answer has no text");

  // Some models wrap the JSON in a code fence or add a sentence around it.
  const start = content.indexOf("{");
  const end = content.lastIndexOf("}");
  if (start === -1 || end <= start) throw new UnusableAnswer("the answer holds no JSON object");
  try {
    return JSON.parse(content.slice(start, end + 1));
  } catch {
    throw new UnusableAnswer("the answer is not valid JSON");
  }
}

/** Token counts as the model reports them, for the log line. Missing counts are null. */
export function readUsage(result: unknown): { input: number | null; output: number | null } {
  const usage = isRecord(result) && isRecord(result.usage) ? result.usage : {};
  const count = (value: unknown) => (typeof value === "number" ? value : null);
  return { input: count(usage.prompt_tokens), output: count(usage.completion_tokens) };
}
