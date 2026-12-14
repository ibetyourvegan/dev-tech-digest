/** The page asks about one video. Only a POST for an unknown id can reach GitHub. */

import { timestamp } from "./briefing";
import { corsHeaders, isForeignOrigin, json, MESSAGES, preflight } from "./http";
import { nextReset } from "./paste-quota";
import { failed, type Paste, queryId, readJson, secondsLeft, videoId } from "./paste-store";
import type { Service } from "./service";
import { isRecord } from "./text";

type Cors = Record<string, string>;

function invalid(cors: Cors, message = "Send an 11-character YouTube video ID.", status = 400) {
  return json({ ok: false, state: "invalid", reason: "bad_request", message }, status, cors);
}

function unavailable(cors: Cors, reason: "not_configured" | "start_failed") {
  const message = reason === "not_configured"
    ? "Video summaries are not configured right now."
    : "The summary service is unavailable right now. Please try again later.";
  return json({ ok: false, state: "unavailable", reason, message }, 503, cors);
}

function pending(id: string, started_at: string, cors: Cors) {
  return json({ ok: true, state: "pending", id, started_at, poll_after_seconds: 5 }, 202, cors);
}

function known(id: string, entry: Paste, now: Date, cors: Cors) {
  if (entry.state === "pending") return pending(id, entry.started_at, cors);
  if (entry.state === "failed") {
    return json({
      ok: false, state: "failed", id, reason: entry.reason, message: entry.message,
      retry_after_seconds: secondsLeft(entry, now),
    }, 200, cors);
  }
  return json({ ok: true, state: "done", id, video: entry.video, finished_at: entry.finished_at }, 200, cors);
}

export async function handleSummarize(request: Request, service: Service): Promise<Response> {
  const origin = request.headers.get("Origin");
  if (request.method === "OPTIONS") {
    const response = preflight(origin, service.allowedOrigins);
    response.headers.set("Cache-Control", "no-store");
    return response;
  }
  const cors = corsHeaders(origin, service.allowedOrigins);
  if (isForeignOrigin(origin, service.allowedOrigins)) return invalid(cors, MESSAGES.origin, 403);
  if (request.method !== "GET" && request.method !== "POST") {
    return invalid(cors, "This address only answers GET and POST requests.", 405);
  }

  let id;
  if (request.method === "POST") {
    if (!/^application\/json(?:\s*;|$)/i.test(request.headers.get("Content-Type") ?? "")) {
      return invalid(cors, MESSAGES.not_json);
    }
    const body = await readJson(request, 256);
    id = isRecord(body) ? videoId(body.id) : null;
  } else {
    id = queryId(request);
  }
  if (!id) return invalid(cors);
  if (!service.paste.configured) return unavailable(cors, "not_configured");

  try {
    const now = service.now();
    const entry = await service.paste.store.read(id, now);
    if (entry) return known(id, entry, now, cors);
    if (request.method === "GET") {
      const message = "No summary is available for this video. You can submit it again.";
      return json({ ok: false, state: "unknown", reason: "unknown", message }, 404, cors);
    }

    const { paste } = service;
    if (await paste.inDigest(id)) return json({ ok: true, state: "in_digest", id }, 200, cors);
    const answer = await paste.store.update(() => reserve(id, service, cors));
    if (answer instanceof Response) return answer;

    // Both KV writes succeeded. Never retry a dispatch after a network error.
    // GitHub may have received it even if we lost the response.
    if (!(await paste.dispatch(id))) {
      service.log({ event: "summarize", id, reason: "start_failed" });
      const end = service.now();
      await paste.store.save(id, failed(end, paste.limits.perVideo), end);
      return unavailable(cors, "start_failed");
    }
    service.log({ event: "summarize", id, reason: "started" });
    return pending(id, answer, cors);
  } catch {
    // Includes an unreadable digest. We cannot rule out a duplicate, so do not start a run.
    service.log({ event: "summarize", id, reason: "service_error" });
    return unavailable(cors, "start_failed");
  }
}

/** Returns the start timestamp if the allowance and the pending entry were both saved. */
async function reserve(id: string, service: Service, cors: Cors): Promise<Response | string> {
  const { paste } = service;
  const now = service.now();
  // Another request might have arrived while we were fetching the digest.
  const entry = await paste.store.read(id, now);
  if (entry) return known(id, entry, now, cors);
  const run = await paste.quota.reserve(now);
  if (run === null) {
    const message = "Today's allowance for pasted videos is used up. It resets at midnight US Pacific time.";
    return json({ ok: false, state: "limit", reason: "daily_limit", message, resets_at: nextReset(now) }, 429, cors);
  }
  const started_at = timestamp(now);
  await paste.store.save(id, { state: "pending", started_at, run, reserved: paste.limits.perVideo }, now);
  return started_at;
}
