import { describe, expect, it } from "vitest";
import { nextReset, pacificDay } from "../src/paste-quota";
import { DAY, DONE, FAILED, ID, KEY, OTHER, setup } from "./paste-fakes";

describe("paste reservations", () => {
  it.each([
    [12, 0], [13, 0], [2, 3901], [3, 6300],
  ])("does not dispatch past the brake at %i starts and %i seconds", async (started, seconds) => {
    const h = setup();
    h.kv.entries.set(DAY, JSON.stringify({ started, seconds }));
    const response = await h.start();
    expect(response.status).toBe(429);
    expect(await response.json()).toEqual({
      ok: false, state: "limit", reason: "daily_limit", message: expect.any(String), resets_at: "2026-12-15T08:00:00Z",
    });
    expect(h.kv.writes + h.outside.dispatches.length).toBe(0);
  });

  it("accepts the exact boundary, then answers repeats even when full", async () => {
    const h = setup();
    h.kv.entries.set(DAY, JSON.stringify({ started: 11, seconds: 3900 }));
    expect((await h.start()).status).toBe(202);
    expect(h.usage()).toEqual({ started: 12, seconds: 6300 });
    expect((await h.start(OTHER)).status).toBe(429);
    expect((await h.start()).status).toBe(202);
    await h.result();
    expect(h.usage()).toEqual({ started: 12, seconds: 4028 });
    expect((await h.start(OTHER)).status).toBe(429);
    expect((await h.start()).status).toBe(200);
    expect(h.outside.dispatches).toHaveLength(1);
  });

  it("uses configured limits and reports reserved and actual seconds separately from briefing usage", async () => {
    const h = setup({ MAX_PASTES_PER_DAY: "2", PASTE_SECONDS_PER_DAY: "430", PASTE_MAX_VIDEO_SECONDS: "300" });
    await h.start();
    expect(await h.health()).toMatchObject({ briefings_today: 0, pastes_today: 1, paste_seconds_today: 300 });
    expect((await h.start(OTHER)).status).toBe(429);
    await h.result();
    expect(await h.health()).toMatchObject({ briefings_today: 0, pastes_today: 1, paste_seconds_today: 128 });
    expect((await h.start(OTHER)).status).toBe(202);
    expect(h.usage()).toEqual({ started: 2, seconds: 428 });
    expect((await h.result({ ...FAILED, seconds_used: 301 }, OTHER)).status).toBe(400);
    expect((await h.start("AAAAAAAAAA1")).status).toBe(429);
  });

  it("serializes concurrent reservations for different ids on this Worker", async () => {
    const h = setup({ MAX_PASTES_PER_DAY: 1 });
    const results = await Promise.all([h.start(ID), h.start(OTHER)]);
    expect(results.map((result) => result.status).sort()).toEqual([202, 429]);
    expect(h.outside.dispatches).toHaveLength(1);
  });

  it("never starts work if only the pending write fails", async () => {
    const h = setup();
    const put = h.kv.put.bind(h.kv);
    h.kv.put = async (key, value, options) => {
      if (key === KEY) throw new Error("write failed");
      return put(key, value, options);
    };
    expect((await h.start()).status).toBe(503);
    expect(h.outside.dispatches).toHaveLength(0);
  });

  it("remembers a pending entry and the highest start count across stale KV misses", async () => {
    const h = setup({ MAX_PASTES_PER_DAY: 1 });
    await h.start();
    h.kv.entries.clear();
    expect((await h.start()).status).toBe(202);
    expect((await h.start(OTHER)).status).toBe(429);
    expect(h.outside.dispatches).toHaveLength(1);
  });

  it("does not deduct a reservation from a day that predates it at another location", async () => {
    const a = setup();
    await a.start(OTHER);
    await a.start(ID);
    const b = setup();
    b.kv.entries.set(KEY, a.kv.entries.get(KEY)!);
    b.kv.entries.set(DAY, JSON.stringify({ started: 1, seconds: 900 }));
    expect((await b.result()).status).toBe(204);
    expect(b.usage()).toEqual({ started: 1, seconds: 900 });
  });

  it("settles on the original Pacific day when the result arrives after midnight", async () => {
    const h = setup();
    h.setTime("2026-12-15T07:59:55Z");
    await h.start();
    h.advance(60);
    expect(await h.health()).toMatchObject({ pastes_today: 0, paste_seconds_today: 0 });
    await h.start(OTHER);
    await h.result({ ...DONE, finished_at: "2026-12-15T08:00:50Z" });
    expect(h.usage()).toEqual({ started: 1, seconds: 128 });
    expect(await h.health()).toMatchObject({ pastes_today: 1, paste_seconds_today: 2400 });
  });

  it.each([
    ["2026-07-12T06:59:59Z", "2026-07-11", "2026-07-12T07:00:00Z"],
    ["2026-12-14T07:59:59Z", "2026-12-13", "2026-12-14T08:00:00Z"],
    ["2026-03-08T08:00:00Z", "2026-03-08", "2026-03-09T07:00:00Z"],
    ["2026-11-01T07:00:00Z", "2026-11-01", "2026-11-02T08:00:00Z"],
  ])("finds the day and next midnight at %s, including daylight saving changes", (at, day, midnight) => {
    expect(pacificDay(new Date(at))).toBe(day);
    expect(nextReset(new Date(at))).toBe(midnight);
  });
});
