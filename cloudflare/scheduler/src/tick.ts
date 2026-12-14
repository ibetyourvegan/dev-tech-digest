/**
 * One tick of the clock: ask GitHub for the recent runs, decide, start a run if one is due.
 *
 * At most two requests, both to api.github.com: one "list runs", and one "dispatch" when a run
 * is due. tick() never throws. Whatever happens comes back as one Outcome, which index.ts
 * prints as one log line, so the Cloudflare dashboard shows a plain history:
 *
 *   {"event":"tick","decision":"skipped","reason":"fresh","age_minutes":21}
 *   {"event":"tick","decision":"dispatched","reason":"stale","age_minutes":60}
 *   {"event":"tick","decision":"failed","reason":"auth_rejected","step":"list","http_status":401}
 */

import { decide } from "./decide";
import { type Env, readSettings, type Settings } from "./settings";

const GITHUB_API = "https://api.github.com";
const API_VERSION = "2022-11-28";
const REQUEST_TIMEOUT_MS = 10_000;
/** Enough to look past a burst of push runs; the runs of one hour are a handful. */
const RUNS_PER_PAGE = 20;

export type FailureReason =
  | "misconfigured" // a setting or the token is missing
  | "auth_rejected" // 401 or 403: the token is wrong, expired or lacks the Actions permission
  | "workflow_not_found" // 404: wrong repository or workflow file name
  | "rate_limited" // 429, or 403 with the rate limit headers
  | "github_unavailable" // 5xx, a timeout or no connection: GitHub's problem, the next tick retries
  | "dispatch_rejected" // 422: the ref does not exist or the workflow has no workflow_dispatch trigger
  | "unexpected_status" // any other status, a redirect included
  | "unexpected_error"; // a bug of ours; logged, never thrown

export interface Outcome {
  event: "tick";
  decision: "dispatched" | "skipped" | "failed";
  reason: string;
  /** Minutes since the newest full run started; null when there is none or it is unknown. */
  age_minutes: number | null;
  /** Which request failed. Only on failures that came from a request. */
  step?: "list" | "dispatch";
  http_status?: number;
  /** Short context for a failure. Never holds the token. */
  detail?: string;
}

type Fetch = (input: string, init: RequestInit) => Promise<Response>;

export async function tick(env: Env, fetchFn: Fetch, now: Date): Promise<Outcome> {
  const settings = readSettings(env);
  if ("missing" in settings) {
    return failed("misconfigured", { detail: `missing or malformed: ${settings.missing.join(", ")}` });
  }
  try {
    return await run(settings, fetchFn, now);
  } catch (error) {
    return failed("unexpected_error", { detail: describe(error, settings.token) });
  }
}

async function run(settings: Settings, fetchFn: Fetch, now: Date): Promise<Outcome> {
  const workflow = `${GITHUB_API}/repos/${settings.repo}/actions/workflows/${settings.workflowFile}`;

  const list = await request(fetchFn, settings, "GET", `${workflow}/runs?per_page=${RUNS_PER_PAGE}`);
  if (!list.ok) return failed(list.reason, { step: "list", ...list.context });

  const decision = decide(await readJson(list.response), now, settings);
  if (decision.action === "skip") {
    return { event: "tick", decision: "skipped", reason: decision.reason, age_minutes: decision.ageMinutes };
  }

  const dispatch = await request(fetchFn, settings, "POST", `${workflow}/dispatches`, { ref: settings.gitRef });
  if (!dispatch.ok) {
    return failed(dispatch.reason, { step: "dispatch", age_minutes: decision.ageMinutes, ...dispatch.context });
  }
  return { event: "tick", decision: "dispatched", reason: decision.reason, age_minutes: decision.ageMinutes };
}

type RequestResult =
  | { ok: true; response: Response }
  | { ok: false; reason: FailureReason; context: { http_status?: number; detail?: string } };

/** One request to api.github.com. The token is sent here and nowhere else. */
async function request(
  fetchFn: Fetch,
  settings: Settings,
  method: "GET" | "POST",
  url: string,
  body?: unknown,
): Promise<RequestResult> {
  let response: Response;
  try {
    response = await fetchFn(url, {
      method,
      headers: {
        Accept: "application/vnd.github+json",
        Authorization: `Bearer ${settings.token}`,
        "X-GitHub-Api-Version": API_VERSION,
        "User-Agent": "dev-tech-digest-scheduler", // GitHub refuses requests without one
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
      // A redirect is never followed, so the token cannot travel to another host.
      redirect: "manual",
      signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    });
  } catch (error) {
    // A timeout, a DNS failure, a dropped connection.
    return { ok: false, reason: "github_unavailable", context: { detail: describe(error, settings.token) } };
  }
  if (response.status >= 200 && response.status < 300) return { ok: true, response };
  return { ok: false, reason: classify(response), context: { http_status: response.status } };
}

/** What a failed status means for the person reading the log. */
export function classify(response: Pick<Response, "status" | "headers">): FailureReason {
  const { status, headers } = response;
  const limited = headers.get("x-ratelimit-remaining") === "0" || headers.has("retry-after");
  if (status === 429 || (status === 403 && limited)) return "rate_limited";
  if (status === 401 || status === 403) return "auth_rejected";
  if (status === 404) return "workflow_not_found";
  if (status === 422) return "dispatch_rejected";
  if (status >= 500) return "github_unavailable";
  return "unexpected_status";
}

/** A body that is not JSON becomes null, which decide() reports as a bad payload. */
async function readJson(response: Response): Promise<unknown> {
  try {
    return await response.json();
  } catch {
    return null;
  }
}

function failed(reason: FailureReason, context: Partial<Outcome> = {}): Outcome {
  return { event: "tick", decision: "failed", reason, age_minutes: null, ...context };
}

/** A short text for the log. The token is cut out, should an error message ever repeat it. */
function describe(error: unknown, token: string): string {
  const text = error instanceof Error ? `${error.name}: ${error.message}` : String(error);
  return text.split(token).join("[token]").slice(0, 200);
}
