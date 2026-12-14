/**
 * The server's own copy of the digest data (data/videos.json, published by the pipeline).
 *
 * The briefing never trusts the visitor's browser for content: titles, summaries, key points
 * and timestamps all come from this copy. Only videos with a finished summary are kept.
 */

import { clip, isRecord, tidy } from "./text";

export interface KeyPoint {
  /** Second in the video where the point starts, or null when the summary has no timestamp. */
  t: number | null;
  text: string;
}

export interface DigestVideo {
  id: string;
  title: string;
  channel: string;
  topic: string;
  tldr: string;
  tools: string[];
  keyPoints: KeyPoint[];
  publishedAt: string; // UTC, "2026-12-14T14:00:37Z"
  summarizedAt: string; // changes when a better model rewrites the summary
}

export interface Digest {
  /** `updated_at` of the data file: when the pipeline last wrote it. */
  asOf: string | null;
  /** Videos with a finished summary, newest first. */
  videos: DigestVideo[];
}

export class DigestUnavailable extends Error {}

// Size caps for everything that goes into the prompt. The summary fields (TL;DR, key points,
// tool names) use the numbers the pipeline applies when it stores a summary
// (digest/summarize/step.py). The title has its own cap here, and so do the channel and the
// topic further down, because the pipeline does not cap those. Together they make sure a damaged
// data file cannot blow up the prompt, and with it the neuron budget.
const MAX_TITLE_CHARS = 200;
const MAX_TLDR_CHARS = 400;
const MAX_POINT_CHARS = 300;
const MAX_TOOL_CHARS = 60;
const MAX_KEY_POINTS = 5;
const MAX_TOOLS = 12;

/** Read videos.json. Throws DigestUnavailable when the file as a whole is not what we expect. */
export function parseDigest(raw: unknown): Digest {
  if (!isRecord(raw) || !Array.isArray(raw.videos)) {
    throw new DigestUnavailable("videos.json has no list of videos");
  }
  const videos = raw.videos.map(readVideo).filter((video): video is DigestVideo => video !== null);
  // ISO timestamps in UTC sort correctly as plain strings.
  videos.sort((a, b) => (a.publishedAt < b.publishedAt ? 1 : a.publishedAt > b.publishedAt ? -1 : 0));
  return { asOf: tidy(raw.updated_at) || null, videos };
}

/** One video, or null when it has no finished summary or lacks a field the briefing needs. */
function readVideo(entry: unknown): DigestVideo | null {
  if (!isRecord(entry) || entry.summary_status !== "ok" || !isRecord(entry.summary)) return null;
  const summary = entry.summary;
  const id = tidy(entry.id);
  const title = tidy(entry.title);
  const tldr = tidy(summary.tldr);
  const keyPoints = (Array.isArray(summary.key_points) ? summary.key_points : [])
    .map(readKeyPoint)
    .filter((point): point is KeyPoint => point !== null)
    .slice(0, MAX_KEY_POINTS);
  if (!id || !title || !tldr || keyPoints.length === 0) return null;

  return {
    id,
    title: clip(title, MAX_TITLE_CHARS),
    channel: clip(tidy(entry.channel_name), 80),
    topic: clip(tidy(summary.topic), 40) || "Other",
    tldr: clip(tldr, MAX_TLDR_CHARS),
    tools: (Array.isArray(summary.tools) ? summary.tools : [])
      .map(tidy)
      .filter((tool) => tool && tool.length <= MAX_TOOL_CHARS)
      .slice(0, MAX_TOOLS),
    keyPoints,
    publishedAt: tidy(entry.published_at),
    summarizedAt: tidy(summary.created_at),
  };
}

function readKeyPoint(entry: unknown): KeyPoint | null {
  if (!isRecord(entry)) return null;
  const text = tidy(entry.text);
  if (!text) return null;
  const t = typeof entry.t === "number" && Number.isInteger(entry.t) && entry.t >= 0 ? entry.t : null;
  return { t, text: clip(text, MAX_POINT_CHARS) };
}

export type DigestLoader = () => Promise<Digest>;

type Fetch = (input: string, init: RequestInit) => Promise<Response>;

/** Before a paste, look at all ids, including pending and failed cards. A stale copy
 * could miss a new card. No need to clean and sort 300 summaries for this lookup. */
export async function inDigest(fetchFn: Fetch, url: string, timeoutMs: number, id: string): Promise<boolean> {
  const response = await fetchFn(url, {
    headers: { Accept: "application/json" },
    signal: AbortSignal.timeout(timeoutMs),
    cache: "no-store",
    redirect: "manual",
  });
  if (!response.ok) throw new DigestUnavailable("digest unavailable");
  const data: unknown = await response.json();
  if (!isRecord(data) || !Array.isArray(data.videos)) throw new DigestUnavailable("videos.json has no list of videos");
  return data.videos.some((entry) => isRecord(entry) && tidy(entry.id) === id);
}

/**
 * A loader that keeps the parsed data in memory for `ttlMs`.
 *
 * A burst of visitors then costs one fetch, not one each. The copy lives as long as the Worker
 * instance does, which is exactly the "brief" cache this needs: no KV write is spent on it.
 * If a refresh fails, the previous copy is served for up to `staleMs` before giving up.
 *
 * Requests that arrive while the first fetch is still on its way each fetch for themselves.
 * Sharing one pending promise between requests is not safe in Workers, and the file sits on a
 * CDN, so a few parallel reads cost nothing.
 */
export function createDigestLoader(
  fetchFn: Fetch,
  url: string,
  options: { ttlMs: number; staleMs: number; timeoutMs: number; now?: () => number },
): DigestLoader {
  const now = options.now ?? Date.now;
  let cached: { digest: Digest; loadedAt: number } | null = null;

  return async () => {
    if (cached && now() - cached.loadedAt < options.ttlMs) return cached.digest;
    try {
      const response = await fetchFn(url, {
        headers: { Accept: "application/json" },
        signal: AbortSignal.timeout(options.timeoutMs),
      });
      if (!response.ok) throw new DigestUnavailable(`the data file answered HTTP ${response.status}`);
      cached = { digest: parseDigest(await response.json()), loadedAt: now() };
      return cached.digest;
    } catch (error) {
      if (cached && now() - cached.loadedAt < options.staleMs) return cached.digest;
      if (error instanceof DigestUnavailable) throw error;
      throw new DigestUnavailable(error instanceof Error ? `${error.name}: ${error.message}` : "fetch failed");
    }
  };
}
