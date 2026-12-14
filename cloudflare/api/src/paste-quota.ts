/** A separate allowance for pasted videos. A missing result costs the full reservation. */

import { timestamp } from "./briefing";
import type { KeyValueStore } from "./cache";
import { COUNTER_TTL_SECONDS } from "./limits";
import { isRecord } from "./text";

const pacific = new Intl.DateTimeFormat("en-CA", {
  timeZone: "America/Los_Angeles", year: "numeric", month: "2-digit", day: "2-digit",
});

export function pacificDay(now: Date): string {
  const parts = Object.fromEntries(pacific.formatToParts(now).map(({ type, value }) => [type, value]));
  return `${parts.year}-${parts.month}-${parts.day}`;
}

export function nextReset(now: Date): string {
  const day = pacificDay(now);
  // Pacific midnight is either 07:00 or 08:00 UTC. Check the date at the earlier
  // candidate so the spring and autumn clock changes use the right offset too.
  const next = new Date(day + "T07:00:00Z");
  next.setUTCDate(next.getUTCDate() + 1);
  if (pacificDay(next) === day) next.setUTCHours(8);
  return timestamp(next);
}

interface Usage {
  started: number;
  seconds: number;
}

export interface PasteLimits {
  runs: number;
  seconds: number;
  perVideo: number;
}

function count(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function parseUsage(raw: string | null): Usage {
  if (raw === null) return { started: 0, seconds: 0 };
  const data: unknown = JSON.parse(raw);
  if (!isRecord(data) || !count(data.started) || !count(data.seconds)) {
    // A damaged counter must never give everyone a second allowance.
    throw new Error("Unreadable paste counter");
  }
  return { started: data.started, seconds: data.seconds };
}

export function createPasteQuota(kv: KeyValueStore, limits: PasteLimits) {
  let seen = { day: "", started: 0, seconds: 0 };

  async function used(now: Date): Promise<Usage> {
    const day = pacificDay(now);
    const stored = parseUsage(await kv.get(`paste-day:v1:${day}`));
    // Starts only go up. Seconds can go down as other locations receive results.
    if (seen.day === day && seen.started > stored.started) {
      return { started: seen.started, seconds: seen.seconds };
    }
    if (day >= seen.day) seen = { day, ...stored };
    return stored;
  }

  async function write(now: Date, next: Usage): Promise<void> {
    const day = pacificDay(now);
    await kv.put(`paste-day:v1:${day}`, JSON.stringify(next), { expirationTtl: COUNTER_TTL_SECONDS });
    if (day >= seen.day) seen = { day, ...next };
  }

  return {
    used,
    async reserve(now: Date): Promise<number | null> {
      const { started, seconds } = await used(now);
      if (started >= limits.runs || seconds + limits.perVideo > limits.seconds) return null;
      await write(now, { started: started + 1, seconds: seconds + limits.perVideo });
      return started + 1;
    },
    async settle(start: Date, run: number, reserved: number, actual: number) {
      if (actual === reserved) return;
      const { started, seconds } = await used(start);
      // Another location might see the pending record before it sees the reservation.
      // Never subtract this run's seconds from an older run's allowance.
      if (started < run || seconds < reserved) throw new Error("Reservation not visible");
      await write(start, { started, seconds: seconds - reserved + actual });
    },
  };
}
