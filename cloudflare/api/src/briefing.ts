/**
 * POST /api/briefing: one personal briefing, start to finish.
 *
 * The order is the design. The cheap checks come first and the expensive step last:
 *
 *   1. CORS, method, origin            no work for a browser on another site
 *   2. body size and field limits      before anything is fetched or stored
 *   3. the server's own data           the visitor sends ids, never content
 *   4. the answer cache                a repeat costs one KV read and no model call
 *   5. the daily counter               our own brake in front of the free allowance
 *   6. the model, checked              at most two calls, each one counted and validated
 *
 * Every failure has one planned answer: bad_request, quota, busy or unavailable, always as JSON
 * with a sentence the page can show. The function never throws, and the reader's profile is
 * never stored and never logged.
 */

import { type Briefing, cleanBriefing, extractAnswer, readUsage, UnusableAnswer } from "./answer";
import { cacheKey, dataStamp, readAnswer, type StoredAnswer, storeAnswer } from "./cache";
import type { DigestVideo } from "./digest";
import { corsHeaders, failure, type FailureReason, isForeignOrigin, json, MESSAGES, preflight, readBody } from "./http";
import { MAX_BODY_BYTES, MAX_PROMPT_VIDEOS, MODEL_TIMEOUT_MS, RETRY_WINDOW_MS } from "./limits";
import { askModel, ModelError } from "./model";
import { briefingSchema, buildBriefingPrompt, SYSTEM_INSTRUCTION } from "./prompt";
import { BadRequest, type BriefingRequest, parseBriefingRequest } from "./request";
import type { Service } from "./service";
import { safeForLog } from "./text";

type WaitUntil = (promise: Promise<unknown>) => void;

export async function handleBriefing(request: Request, service: Service, waitUntil: WaitUntil): Promise<Response> {
  const origin = request.headers.get("Origin");
  if (request.method === "OPTIONS") return preflight(origin, service.allowedOrigins);

  const cors = corsHeaders(origin, service.allowedOrigins);
  const started = Date.now();
  const line: Record<string, unknown> = { event: "briefing" };
  let response: Response;
  try {
    response = await answer(request, service, waitUntil, cors, line);
  } catch (error) {
    // A bug of ours or a KV outage must still end in a JSON answer the page understands.
    line.outcome = "unavailable";
    line.detail = error instanceof Error ? `unexpected ${error.name}` : "unexpected error";
    response = failure("unavailable", MESSAGES.trouble, cors);
  }
  service.log({ ...line, status: response.status, ms: Date.now() - started });
  return response;
}

async function answer(
  request: Request,
  service: Service,
  waitUntil: WaitUntil,
  cors: Record<string, string>,
  line: Record<string, unknown>,
): Promise<Response> {
  const refuse = (reason: FailureReason, message: string, detail: string, status?: number) => {
    line.outcome = reason;
    line.detail = detail;
    return failure(reason, message, cors, status);
  };

  // 1. Who is asking.
  if (request.method !== "POST") return refuse("bad_request", MESSAGES.method, "method", 405);
  if (isForeignOrigin(request.headers.get("Origin"), service.allowedOrigins)) {
    return refuse("bad_request", MESSAGES.origin, "foreign_origin", 403);
  }

  // 2. What is asked. Size first, then the fields.
  if (!(request.headers.get("Content-Type") ?? "").toLowerCase().includes("application/json")) {
    return refuse("bad_request", MESSAGES.not_json, "content_type");
  }
  const body = await readBody(request, MAX_BODY_BYTES);
  if (body === null) return refuse("bad_request", MESSAGES.too_large, "too_large");
  let asked: BriefingRequest;
  try {
    asked = parseBriefingRequest(body);
  } catch (error) {
    if (error instanceof BadRequest) return refuse("bad_request", error.message, "invalid_field");
    throw error;
  }

  if (service.problem) return refuse("unavailable", MESSAGES.setup, service.problem);

  // 3. The data, from our own copy.
  let digest;
  try {
    digest = await service.loadDigest();
  } catch {
    return refuse("unavailable", MESSAGES.no_data, "data_unreadable");
  }
  const candidates = digest.videos.slice(0, MAX_PROMPT_VIDEOS);
  if (candidates.length === 0) return refuse("unavailable", MESSAGES.no_data, "no_summarized_videos");
  line.videos = candidates.length;

  // Bookmarks are looked up here. An id we do not know is ignored.
  const known = new Map(digest.videos.map((video) => [video.id, video]));
  const offered = new Set(candidates.map((video) => video.id));
  const knownSaved = asked.saved.filter((id) => known.has(id));
  const olderSaved = knownSaved.flatMap((id) => (offered.has(id) ? [] : (known.get(id) ?? [])));

  // 4. The cache.
  const key = await cacheKey(asked, knownSaved, dataStamp(candidates), service.model);
  const stored = await readAnswer(service.kv, key);
  if (stored) {
    line.outcome = "cached";
    return json(success(stored, true, digest.asOf), 200, cors);
  }

  // 5. The daily counter. Every model call is counted, before it is made: a failed call has
  //    used neurons too.
  const now = service.now();
  if (!(await service.counter.reserve(now))) return refuse("quota", MESSAGES.quota, "daily_cap");

  // 6. The model.
  const prompt = buildBriefingPrompt(asked, candidates, olderSaved, now.toISOString().slice(0, 10));
  const result = await generate(service, prompt, candidates, line, asked);
  if ("failed" in result) {
    if (result.failed === "quota") {
      await service.counter.close(now);
      return refuse("quota", MESSAGES.quota, "ai_allowance");
    }
    if (result.failed === "config") return refuse("unavailable", MESSAGES.setup, "model_config");
    return refuse("busy", MESSAGES.busy, result.failed);
  }

  const fresh: StoredAnswer = { ...result.briefing, model: service.model, generated_at: timestamp(now) };
  // Stored after the response is on its way. A failed write only costs the next visitor a model call.
  waitUntil(storeAnswer(service.kv, key, fresh).catch(() => service.log({ event: "cache_write_failed" })));
  line.outcome = "ok";
  line.picks = fresh.picks.length;
  return json(success(fresh, false, digest.asOf), 200, cors);
}

type Generated = { briefing: Briefing } | { failed: "quota" | "config" | "capacity" | "timeout" | "unusable" };

/**
 * Ask the model, at most twice.
 *
 * The first try sends the response schema. A second try is made only when the first one ended
 * early with something we could not use: an answer that failed our checks, or a request the
 * model refused (a schema it cannot follow). It asks for plain JSON instead, because the prompt
 * describes the shape too. A spent allowance, a busy model or a timeout is not retried: the
 * same call would fail the same way and the visitor is waiting.
 *
 * The second try is a second model call, so it takes its own place in the daily counter. When
 * the day has none left, the visitor gets the quota answer.
 */
async function generate(
  service: Service,
  prompt: string,
  candidates: DigestVideo[],
  line: Record<string, unknown>,
  reader: BriefingRequest,
): Promise<Generated> {
  const messages = [
    { role: "system" as const, content: SYSTEM_INSTRUCTION },
    { role: "user" as const, content: prompt },
  ];
  const schemas = [briefingSchema(candidates.map((video) => video.id)), null];
  const started = Date.now();

  for (const [index, schema] of schemas.entries()) {
    if (index > 0 && !(await service.counter.reserve(service.now()))) return { failed: "quota" };
    line.attempts = index + 1;
    const timeLeft = MODEL_TIMEOUT_MS - (Date.now() - started);
    try {
      const raw = await askModel(service.ai, service.model, service.schemaStyle, messages, schema, timeLeft);
      const usage = readUsage(raw);
      line.input_tokens = usage.input;
      line.output_tokens = usage.output;
      const { briefing, dropped, rewritten, flaws } = cleanBriefing(extractAnswer(raw), candidates, reader);
      line.dropped = dropped;
      line.rewritten = rewritten;
      if (flaws.length > 0) line.flaws = flaws; // which check failed, never the sentence
      return { briefing };
    } catch (error) {
      if (error instanceof ModelError && error.kind !== "rejected") return { failed: error.kind };
      if (!(error instanceof ModelError) && !(error instanceof UnusableAnswer)) throw error;
      // Kept for the log, unless the error text repeats what the reader wrote.
      line.first_failure ??= safeForLog(error.message, [reader.profile, ...reader.interests].join(" "));
    }
    if (Date.now() - started > RETRY_WINDOW_MS) break;
  }
  return { failed: "unusable" };
}

/** The success body, in the field order of the contract. */
function success(answer: StoredAnswer, cached: boolean, dataAsOf: string | null) {
  return {
    ok: true,
    cached,
    model: answer.model,
    generated_at: answer.generated_at,
    data_as_of: dataAsOf,
    headline: answer.headline,
    picks: answer.picks,
    ...(answer.skip ? { skip: answer.skip } : {}),
  };
}

/** UTC without milliseconds, the format of every other timestamp in the project. */
export function timestamp(date: Date): string {
  return `${date.toISOString().slice(0, 19)}Z`;
}
