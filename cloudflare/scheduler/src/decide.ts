/**
 * The decision of one tick: start a full run of the Digest workflow, or stay silent.
 *
 * A pure function on purpose (list of runs + now + settings -> decision), so the rule can be
 * read in one place and tested without a network.
 *
 * The rule:
 * 1. Runs started by a push do not count. They only publish code and skip summarizing.
 * 2. Cancelled runs do not count either. GitHub cancels a run that is still waiting when a newer
 *    one joins the same concurrency group, so a cancelled run may never have started.
 * 3. If any other run is still on its way (running, queued, ...), do nothing.
 * 4. Otherwise, if the newest other run started MAX_AGE_MINUTES or more ago, or there is none,
 *    start one.
 *
 * Runs started by GitHub's own `schedule` trigger count like any other full run. So once
 * GitHub's scheduler fires on time, this Worker sees those runs and stays silent by itself.
 */

/** Statuses GitHub uses for a run that has not finished yet. */
const UNFINISHED = new Set(["in_progress", "queued", "pending", "waiting", "requested"]);

const PUSH = "push";
const CANCELLED = "cancelled";

export interface DecideSettings {
  maxAgeMinutes: number;
}

export type Decision =
  /** Start a run: there has never been a full run, or the last one is old enough. */
  | { action: "dispatch"; reason: "no_runs" | "stale"; ageMinutes: number | null }
  /** Stay silent: a full run is recent enough, or one is on its way. */
  | { action: "skip"; reason: "fresh" | "active"; ageMinutes: number | null }
  /** Stay silent: the answer of the API is not a list of runs we can read. */
  | { action: "skip"; reason: "bad_payload"; ageMinutes: null };

interface Run {
  event: string;
  status: string;
  conclusion: string | null; // null while the run is not finished
  createdAt: number; // milliseconds since the epoch
}

/**
 * `payload` is the parsed JSON body of "list workflow runs" (GET .../actions/workflows/{file}/runs).
 * It is typed `unknown` because it comes from the network: nothing in it is trusted to be there.
 */
export function decide(payload: unknown, now: Date, settings: DecideSettings): Decision {
  const entries = isRecord(payload) ? payload.workflow_runs : undefined;
  if (!Array.isArray(entries)) {
    return { action: "skip", reason: "bad_payload", ageMinutes: null };
  }
  const runs = entries.map(readRun).filter((run): run is Run => run !== null);
  if (entries.length > 0 && runs.length === 0) {
    // Entries, but not one we can read: the API changed or answered with something else.
    // Staying silent is the safe side. Starting a run on every tick would not be.
    return { action: "skip", reason: "bad_payload", ageMinutes: null };
  }

  const fullRuns = runs.filter((run) => run.event !== PUSH && run.conclusion !== CANCELLED);
  if (fullRuns.length === 0) {
    return { action: "dispatch", reason: "no_runs", ageMinutes: null };
  }

  // The newest by its own timestamp, not by its place in the list.
  const newest = fullRuns.reduce((a, b) => (b.createdAt > a.createdAt ? b : a));
  const ageMinutes = Math.floor((now.getTime() - newest.createdAt) / 60_000);

  if (fullRuns.some((run) => UNFINISHED.has(run.status))) {
    return { action: "skip", reason: "active", ageMinutes };
  }
  if (ageMinutes >= settings.maxAgeMinutes) {
    return { action: "dispatch", reason: "stale", ageMinutes };
  }
  return { action: "skip", reason: "fresh", ageMinutes };
}

/** One entry of `workflow_runs`, or null when it lacks what the rule needs. */
function readRun(entry: unknown): Run | null {
  if (!isRecord(entry)) return null;
  const { event, status, conclusion, created_at: createdAt } = entry;
  if (typeof event !== "string" || typeof status !== "string" || typeof createdAt !== "string") {
    return null;
  }
  const time = Date.parse(createdAt);
  if (Number.isNaN(time)) return null;
  return { event, status, conclusion: typeof conclusion === "string" ? conclusion : null, createdAt: time };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
