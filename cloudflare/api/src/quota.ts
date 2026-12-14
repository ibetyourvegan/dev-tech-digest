/**
 * The per-day ceiling of model calls: our own brake in front of the free Workers AI allowance.
 *
 * One KV key per UTC day (the allowance resets at 00:00 UTC) holds the number of briefings that
 * reached the model. KV has no atomic increment and is eventually consistent, so two requests
 * at the same moment can both read the same number. To narrow that gap, this instance of the
 * Worker also remembers the highest number it has seen and never counts below it.
 *
 * This is a brake, not a lock: a burst across many locations can still overshoot it. The hard
 * stop is Workers AI itself, which refuses calls once the day's allowance is spent. On the free
 * plan that costs nothing, and the visitor gets the same "quota" answer either way.
 */

import type { KeyValueStore } from "./cache";
import { COUNTER_TTL_SECONDS } from "./limits";

export interface DailyCounter {
  /** Briefings that reached the model today, as far as this instance knows. */
  used(now: Date): Promise<number>;
  /** Count one more briefing. False when the day's cap is reached: do not call the model. */
  reserve(now: Date): Promise<boolean>;
  /** Workers AI said the allowance is gone: close the day, so later requests stop at the counter. */
  close(now: Date): Promise<void>;
}

export function createDailyCounter(kv: KeyValueStore, cap: number): DailyCounter {
  const seen = { day: "", count: 0 }; // the highest count this instance has seen today

  async function used(now: Date): Promise<number> {
    const day = utcDay(now);
    if (seen.day !== day) {
      seen.day = day;
      seen.count = 0;
    }
    const stored = Number(await kv.get(keyFor(day)));
    if (Number.isFinite(stored) && stored > seen.count) seen.count = Math.floor(stored);
    return seen.count;
  }

  async function write(now: Date, count: number): Promise<void> {
    seen.count = count;
    try {
      await kv.put(keyFor(utcDay(now)), String(count), { expirationTtl: COUNTER_TTL_SECONDS });
    } catch {
      // KV refuses a second write to one key within a second, and any write once the day's 1,000
      // are spent. The count in memory still holds for this instance, and the request goes on.
    }
  }

  return {
    used,
    async reserve(now) {
      const count = await used(now);
      if (count >= cap) return false;
      await write(now, count + 1);
      return true;
    },
    async close(now) {
      await used(now);
      await write(now, Math.max(seen.count, cap));
    },
  };
}

export function utcDay(now: Date): string {
  return now.toISOString().slice(0, 10);
}

function keyFor(day: string): string {
  return `briefings:${day}`;
}
