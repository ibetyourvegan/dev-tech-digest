/** One KV record per video. Changing the state also changes its lifetime. */

import { timestamp } from "./briefing";
import type { KeyValueStore } from "./cache";
import { readBody } from "./http";
import { isRecord } from "./text";

const TTL = { pending: 240, failed: 300, done: 30 * 24 * 60 * 60 };

// Only these sentences can reach visitors, even if a run sends a provider's error text.
const messages = {
  not_found: "YouTube could not find a public video with this ID.",
  live: "This video is live or has not started yet. Try again when it has ended.",
  unavailable: "The AI could not open this video and its description is too short to summarize.",
  busy: "The AI service is busy or took too long, so please try again later.",
  quota: "The free AI quota is used up until midnight US Pacific time.",
  not_configured: "Video summaries are not configured right now.",
  error: "We could not summarize this video, so please try again later.",
};

type Reason = keyof typeof messages;
type Pending = { state: "pending"; started_at: string; reserved: number; run: number };
type Result = { schema_version: 1; seconds_used: number; finished_at: string } & (
  | { state: "done"; video: Record<string, unknown> }
  | { state: "failed"; reason: Reason; message: string }
);
export type Paste = (Pending | Result) & { saved_at: number };

export function videoId(raw: unknown): string | null {
  return typeof raw === "string" && /^[A-Za-z0-9_-]{11}$/.test(raw) ? raw : null;
}

export function queryId(request: Request): string | null {
  const ids = new URL(request.url).searchParams.getAll("id");
  return ids.length === 1 ? videoId(ids[0]) : null;
}

export async function readJson(request: Request, bytes: number): Promise<unknown> {
  try {
    const body = await readBody(request, bytes);
    return body === null ? null : JSON.parse(body);
  } catch {
    return null;
  }
}

function validTime(value: unknown): value is string {
  return typeof value === "string" && Number.isFinite(Date.parse(value)) && timestamp(new Date(value)) === value;
}

function isReason(value: unknown): value is Reason {
  return typeof value === "string" && Object.hasOwn(messages, value);
}

/** Check the workflow's result on arrival and again when reading it from KV. */
export function parseResult(raw: unknown, id: string, maximum: number): Result | null {
  if (!isRecord(raw) || raw.schema_version !== 1 || !validTime(raw.finished_at)) return null;
  const seconds = raw.seconds_used;
  if (typeof seconds !== "number" || !Number.isInteger(seconds) || seconds < 0 || seconds > maximum) return null;
  const base = { schema_version: 1, seconds_used: seconds, finished_at: raw.finished_at } as const;

  if (raw.state === "failed") {
    if (!isReason(raw.reason) || typeof raw.message !== "string" || !raw.message.trim()) return null;
    return { ...base, state: "failed", reason: raw.reason, message: messages[raw.reason] };
  }
  const video = raw.video;
  if (raw.state !== "done" || !isRecord(video) || video.id !== id || video.summary_status !== "ok") return null;
  if (!isRecord(video.summary) || typeof video.summary.tldr !== "string" || !video.summary.tldr.trim()) return null;
  return { ...base, state: "done", video };
}

export function failed(now: Date, seconds: number): Result {
  return {
    schema_version: 1, state: "failed", reason: "error", message: messages.error,
    seconds_used: seconds, finished_at: timestamp(now),
  };
}

export function secondsLeft(entry: Paste, now: Date): number {
  return TTL[entry.state] - Math.floor((now.getTime() - entry.saved_at) / 1000);
}

function parseEntry(text: string | null, id: string): Paste | null {
  if (text === null) return null;
  const raw: unknown = JSON.parse(text);
  if (!isRecord(raw) || typeof raw.saved_at !== "number" || !Number.isSafeInteger(raw.saved_at)) {
    throw new Error("Unreadable paste entry");
  }
  const { started_at, run, reserved, saved_at } = raw;
  if (raw.state === "pending" && validTime(started_at) &&
      typeof run === "number" && Number.isSafeInteger(run) && run > 0 &&
      typeof reserved === "number" && Number.isSafeInteger(reserved) && reserved > 0) {
    return { state: "pending", started_at, reserved, run, saved_at };
  }
  const result = parseResult(raw, id, Number.MAX_SAFE_INTEGER);
  if (!result) throw new Error("Unreadable paste result");
  return { ...result, saved_at };
}

export function createPasteStore(kv: KeyValueStore) {
  // KV may briefly return an older state. Keep a small number of recent entries here
  // so this instance cannot dispatch twice or credit a replayed result twice.
  const recent = new Map<string, Paste>();
  let writing = false;

  function remember(id: string, value: Paste) {
    recent.set(id, value);
    if (recent.size > 32) recent.delete(recent.keys().next().value!);
  }

  async function read(id: string, now: Date): Promise<Paste | null> {
    const stored = parseEntry(await kv.get(`paste:v1:${id}`), id);
    const local = recent.get(id);
    if (local && secondsLeft(local, now) > 0) {
      if (!stored || local.saved_at > stored.saved_at) return local;
      if (stored.state === "pending" && local.state !== "pending") return local;
    }
    if (!stored || secondsLeft(stored, now) <= 0) return null;
    remember(id, stored);
    return stored;
  }

  async function save(id: string, entry: Pending | Result, now: Date) {
    // The Worker's clock determines how long to block retries.
    const value = { ...entry, saved_at: now.getTime() };
    await kv.put(`paste:v1:${id}`, JSON.stringify(value), { expirationTtl: TTL[entry.state] });
    remember(id, value);
  }

  // Serialize just the short read/update of both keys on this Worker. Do not share
  // request promises between Workers requests or wait for GitHub inside the section.
  async function update<T>(work: () => Promise<T>): Promise<T> {
    for (const delay of [10, 50, 100, 200, 400]) {
      if (!writing) break;
      await new Promise((resolve) => setTimeout(resolve, delay));
    }
    if (writing) throw new Error("Paste store busy");
    writing = true;
    try {
      return await work();
    } finally {
      writing = false;
    }
  }

  return { read, save, update };
}
