import { describe, expect, it } from "vitest";
import { createDailyCounter } from "../src/quota";
import { FakeKv } from "./fakes";

const DAY_ONE = new Date("2026-12-14T23:59:30Z");
const DAY_TWO = new Date("2026-12-15T00:00:10Z");
const KEY = "briefings:2026-12-14";

describe("the daily counter", () => {
  it("counts each reserved briefing under the key of the UTC day", async () => {
    const kv = new FakeKv();
    const counter = createDailyCounter(kv, 150);

    expect(await counter.reserve(DAY_ONE)).toBe(true);
    expect(await counter.reserve(DAY_ONE)).toBe(true);

    expect(kv.entries.get(KEY)).toBe("2");
    expect(kv.ttls.get(KEY)).toBe(172_800); // old days delete themselves
    expect(await counter.used(DAY_ONE)).toBe(2);
  });

  it("refuses at the cap without spending a KV write", async () => {
    const kv = new FakeKv();
    kv.entries.set(KEY, "150");
    const counter = createDailyCounter(kv, 150);

    expect(await counter.reserve(DAY_ONE)).toBe(false);
    expect(kv.writes).toBe(0);
  });

  it("starts again on the next UTC day", async () => {
    const kv = new FakeKv();
    kv.entries.set(KEY, "150");
    const counter = createDailyCounter(kv, 150);

    expect(await counter.reserve(DAY_ONE)).toBe(false);
    expect(await counter.reserve(DAY_TWO)).toBe(true);
    expect(kv.entries.get("briefings:2026-12-15")).toBe("1");
  });

  it("never counts below what this instance has already seen, even when KV answers late", async () => {
    const kv = new FakeKv();
    const counter = createDailyCounter(kv, 3);
    await counter.reserve(DAY_ONE);
    await counter.reserve(DAY_ONE);
    kv.entries.set(KEY, "0"); // an edge location that has not seen our writes yet

    expect(await counter.reserve(DAY_ONE)).toBe(true); // the third
    kv.entries.delete(KEY);
    expect(await counter.reserve(DAY_ONE)).toBe(false); // the cap holds from memory
  });

  it("takes a higher number from KV, written by another instance", async () => {
    const kv = new FakeKv();
    const counter = createDailyCounter(kv, 150);
    await counter.reserve(DAY_ONE);
    kv.entries.set(KEY, "40");

    expect(await counter.used(DAY_ONE)).toBe(40);
  });

  it("keeps working when KV refuses the write", async () => {
    const kv = new FakeKv();
    kv.failWrites = true;
    const counter = createDailyCounter(kv, 2);

    expect(await counter.reserve(DAY_ONE)).toBe(true);
    expect(await counter.reserve(DAY_ONE)).toBe(true);
    expect(await counter.reserve(DAY_ONE)).toBe(false);
  });

  it("closes the day when the AI allowance is gone", async () => {
    const kv = new FakeKv();
    const counter = createDailyCounter(kv, 150);
    await counter.reserve(DAY_ONE);

    await counter.close(DAY_ONE);

    expect(kv.entries.get(KEY)).toBe("150");
    expect(await counter.reserve(DAY_ONE)).toBe(false);
    expect(await counter.reserve(DAY_TWO)).toBe(true);
  });

  it("ignores a damaged value in KV", async () => {
    const kv = new FakeKv();
    kv.entries.set(KEY, "many");
    expect(await createDailyCounter(kv, 150).used(DAY_ONE)).toBe(0);
  });

  it("with a cap of 0 the briefing is switched off", async () => {
    expect(await createDailyCounter(new FakeKv(), 0).reserve(DAY_ONE)).toBe(false);
  });
});
