import { describe, expect, it } from "vitest";
import { decide } from "../src/decide";

const NOW = new Date("2026-12-14T16:00:00Z");
const SETTINGS = { maxAgeMinutes: 58 };

/** A run that started `minutesAgo` minutes before NOW. */
function run(minutesAgo: number, overrides: Record<string, unknown> = {}) {
  return {
    id: 1,
    event: "workflow_dispatch",
    status: "completed",
    conclusion: "success",
    created_at: new Date(NOW.getTime() - minutesAgo * 60_000).toISOString(),
    ...overrides,
  };
}

function decideFor(...runs: unknown[]) {
  return decide({ total_count: runs.length, workflow_runs: runs }, NOW, SETTINGS);
}

describe("decide", () => {
  it("starts the first run when there are no runs yet", () => {
    expect(decideFor()).toEqual({ action: "dispatch", reason: "no_runs", ageMinutes: null });
  });

  it("stays silent while the last full run is fresh", () => {
    expect(decideFor(run(21))).toEqual({ action: "skip", reason: "fresh", ageMinutes: 21 });
  });

  it("stays silent one minute before the limit", () => {
    expect(decideFor(run(57))).toMatchObject({ action: "skip", reason: "fresh", ageMinutes: 57 });
  });

  it("starts a run exactly at the limit", () => {
    expect(decideFor(run(58))).toEqual({ action: "dispatch", reason: "stale", ageMinutes: 58 });
  });

  it("starts a run when the last one is older than the limit", () => {
    expect(decideFor(run(185))).toEqual({ action: "dispatch", reason: "stale", ageMinutes: 185 });
  });

  it.each(["in_progress", "queued", "pending", "waiting", "requested"])(
    "stays silent while a run is %s, however old it is",
    (status) => {
      expect(decideFor(run(90, { status, conclusion: null }))).toMatchObject({ action: "skip", reason: "active" });
    },
  );

  it("stays silent when an old run is still running behind a newer finished one", () => {
    const decision = decideFor(run(70), run(130, { status: "in_progress", conclusion: null }));
    expect(decision).toMatchObject({ action: "skip", reason: "active" });
  });

  it("does not count push runs: with only push runs, a full run is due", () => {
    const decision = decideFor(run(3, { event: "push" }), run(40, { event: "push" }));
    expect(decision).toEqual({ action: "dispatch", reason: "no_runs", ageMinutes: null });
  });

  it("does not let a running push run hold back a due full run", () => {
    const decision = decideFor(run(2, { event: "push", status: "in_progress", conclusion: null }), run(75));
    expect(decision).toEqual({ action: "dispatch", reason: "stale", ageMinutes: 75 });
  });

  it("measures the age from the newest full run, not from a newer push run", () => {
    expect(decideFor(run(5, { event: "push" }), run(30))).toMatchObject({ action: "skip", ageMinutes: 30 });
  });

  it("stays silent when GitHub's own schedule has just run", () => {
    expect(decideFor(run(12, { event: "schedule" }), run(72))).toEqual({
      action: "skip",
      reason: "fresh",
      ageMinutes: 12,
    });
  });

  it("counts a failed run like any other: the next one waits for the limit", () => {
    expect(decideFor(run(10, { conclusion: "failure" }))).toMatchObject({ action: "skip", reason: "fresh" });
    expect(decideFor(run(60, { conclusion: "failure" }))).toMatchObject({ action: "dispatch", reason: "stale" });
  });

  it("does not count a cancelled run: it may never have started", () => {
    // A push while a full run waits makes GitHub cancel the waiting run.
    expect(decideFor(run(5, { conclusion: "cancelled" }), run(70))).toEqual({
      action: "dispatch",
      reason: "stale",
      ageMinutes: 70,
    });
    expect(decideFor(run(5, { conclusion: "cancelled" }), run(20))).toMatchObject({ action: "skip", reason: "fresh" });
    expect(decideFor(run(5, { conclusion: "cancelled" }))).toMatchObject({ action: "dispatch", reason: "no_runs" });
  });

  it("reads a run without a conclusion as one that counts", () => {
    expect(decideFor(run(10, { conclusion: undefined }))).toMatchObject({ action: "skip", reason: "fresh" });
  });

  it("finds the newest run even when the list is not sorted", () => {
    expect(decideFor(run(200), run(15), run(90))).toMatchObject({ action: "skip", ageMinutes: 15 });
  });

  it("treats a run dated in the future (clock skew) as fresh", () => {
    expect(decideFor(run(-2))).toMatchObject({ action: "skip", reason: "fresh" });
  });

  describe("malformed API payloads", () => {
    it.each([
      ["null", null],
      ["a string", "Not Found"],
      ["an array", [run(10)]],
      ["an error object", { message: "Bad credentials" }],
      ["workflow_runs that is not a list", { workflow_runs: "none" }],
    ])("stays silent on %s", (_name, payload) => {
      expect(decide(payload, NOW, SETTINGS)).toEqual({ action: "skip", reason: "bad_payload", ageMinutes: null });
    });

    it("stays silent when no entry of the list can be read", () => {
      const decision = decideFor({ event: "schedule" }, "run", null, run(10, { created_at: "yesterday" }));
      expect(decision).toEqual({ action: "skip", reason: "bad_payload", ageMinutes: null });
    });

    it("ignores unreadable entries next to readable ones", () => {
      const decision = decideFor(null, run(10, { status: 7 }), run(80));
      expect(decision).toEqual({ action: "dispatch", reason: "stale", ageMinutes: 80 });
    });
  });
});
