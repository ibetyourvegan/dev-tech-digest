/**
 * The answer cache in KV.
 *
 * The same reader asking twice on the same data gets the stored answer and no model call.
 * The key is a SHA-256 hash, so KV never holds the profile itself: only the answer, for 24 hours.
 */

import type { Briefing } from "./answer";
import type { DigestVideo } from "./digest";
import { CACHE_TTL_SECONDS } from "./limits";
import type { BriefingRequest } from "./request";
import { isRecord, tidy } from "./text";

/** The part of KV this service uses. Tests pass a Map-backed fake. */
export interface KeyValueStore {
  get(key: string): Promise<string | null>;
  put(key: string, value: string, options?: { expirationTtl?: number }): Promise<void>;
}

/** Bump when the prompt or the answer shape changes, so old answers are not served. */
const VERSION = "v2";

export interface StoredAnswer extends Briefing {
  model: string;
  generated_at: string;
}

/**
 * A stamp of the data a briefing was made from: the offered videos and when each summary was
 * written. It changes when a video arrives or a summary is rewritten, and it does not change
 * when the pipeline only refreshes view counts, so the hourly run does not empty the cache.
 */
export function dataStamp(candidates: DigestVideo[]): string {
  return candidates.map((video) => `${video.id}@${video.summarizedAt}`).join(",");
}

/**
 * The cache key for one request on one state of the data.
 *
 * The reader's text is normalized first, so "MCP,  Agents" and "agents, mcp" share an answer.
 * `saved` holds only bookmarks the server knows, so an unknown id cannot mint a new key.
 */
export async function cacheKey(
  request: BriefingRequest,
  knownSaved: string[],
  stamp: string,
  model: string,
): Promise<string> {
  const material = JSON.stringify({
    version: VERSION,
    model,
    profile: normalize(request.profile),
    interests: [...new Set(request.interests.map(normalize))].sort(),
    saved: [...knownSaved].sort(),
    data: stamp,
  });
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(material));
  const hex = [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
  return `briefing:${VERSION}:${hex}`;
}

function normalize(text: string): string {
  return tidy(text.normalize("NFKC")).toLowerCase();
}

/** A stored answer, or null on a miss. A damaged entry counts as a miss. */
export async function readAnswer(kv: KeyValueStore, key: string): Promise<StoredAnswer | null> {
  const text = await kv.get(key);
  if (text === null) return null;
  try {
    const value: unknown = JSON.parse(text);
    if (isRecord(value) && typeof value.headline === "string" && Array.isArray(value.picks)) {
      return value as unknown as StoredAnswer;
    }
  } catch {
    // fall through to a miss
  }
  return null;
}

export async function storeAnswer(kv: KeyValueStore, key: string, answer: StoredAnswer): Promise<void> {
  await kv.put(key, JSON.stringify(answer), { expirationTtl: CACHE_TTL_SECONDS });
}
