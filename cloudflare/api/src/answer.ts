/**
 * Checking the model's answer before any of it reaches the page.
 *
 * Same idea as clean_summary in the pipeline (digest/summarize/step.py): the response schema
 * helps, but it is not trusted. Here the rule is stricter, because the reader's own text was
 * part of the prompt:
 *
 * - a pick must name a video the server offered; any other id is dropped;
 * - key point numbers outside the video's own list are dropped;
 * - the "moments" on the page are copied from the server's data (time and text), so the model
 *   cannot invent a timestamp or a quote;
 * - the model's own sentences are capped in length and may not carry a clock time, a link or
 *   markup. The only times and links on the page are the ones from the data.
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

/** The answer cannot be used at all. The caller tries once more, then reports "busy". */
export class UnusableAnswer extends Error {}

/** A clock time ("3:45", "1:02:10"), a link or markup: things a sentence of the model may not hold. */
const NOT_PROSE = /\b\d{1,2}:\d{2}\b|https?:\/\/|www\.|[<>＜＞]|```/iu;

/**
 * Turn the raw answer into a briefing. `dropped` counts what was removed, for the log.
 * Throws UnusableAnswer when there is no usable headline: without it there is nothing to show.
 */
export function cleanBriefing(data: unknown, candidates: DigestVideo[]): { briefing: Briefing; dropped: number } {
  if (!isRecord(data)) throw new UnusableAnswer("the answer is not a JSON object");

  const headline = tidy(data.headline);
  if (!headline) throw new UnusableAnswer("the headline is empty");
  if (NOT_PROSE.test(headline)) throw new UnusableAnswer("the headline holds a time, a link or markup");

  const byId = new Map(candidates.map((video) => [video.id, video]));
  const rawPicks = Array.isArray(data.picks) ? data.picks : [];
  const picks: Pick[] = [];
  for (const raw of rawPicks) {
    const pick = readPick(raw, byId);
    if (pick && !picks.some((earlier) => earlier.id === pick.id)) picks.push(pick);
  }
  const kept = picks.slice(0, MAX_PICKS);

  const briefing: Briefing = { headline: clip(headline, MAX_HEADLINE_CHARS), picks: kept };
  // An optional sentence is dropped when it breaks a rule. A required one above is clipped.
  const skip = tidy(data.skip);
  if (skip && length(skip) <= MAX_SKIP_CHARS && !NOT_PROSE.test(skip)) briefing.skip = skip;

  return { briefing, dropped: rawPicks.length - kept.length };
}

/** One pick, or null when it names no video of ours or gives no usable reason. */
function readPick(raw: unknown, byId: Map<string, DigestVideo>): Pick | null {
  if (!isRecord(raw) || typeof raw.id !== "string") return null;
  const video = byId.get(raw.id.trim());
  const why = tidy(raw.why);
  if (!video || !why || NOT_PROSE.test(why)) return null;
  return { id: video.id, why: clip(why, MAX_WHY_CHARS), moments: readMoments(raw.points, video) };
}

/** Key point numbers (counted from 1, as in the prompt) become copies of the server's key points. */
function readMoments(points: unknown, video: DigestVideo): KeyPoint[] {
  const numbers = new Set<number>();
  for (const value of Array.isArray(points) ? points : []) {
    if (typeof value === "number" && Number.isInteger(value) && value >= 1 && value <= video.keyPoints.length) {
      numbers.add(value);
    }
  }
  return [...numbers]
    .slice(0, MAX_MOMENTS)
    .sort((a, b) => a - b) // video order, whatever order the model used
    .map((number) => video.keyPoints[number - 1])
    .filter((point): point is KeyPoint => point !== undefined)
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
