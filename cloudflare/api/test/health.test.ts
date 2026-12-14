import { describe, expect, it } from "vitest";
import { handleBriefing } from "../src/briefing";
import { handleHealth } from "../src/health";
import { briefingRequest, chatResult, FakeAi, harness, PAGE_ORIGIN, PROFILE } from "./fakes";

const healthRequest = (init: RequestInit = {}) => new Request("https://api.example/api/health", init);

describe("GET /api/health", () => {
  it("answers in the shape of the contract", async () => {
    const h = harness({ dailyCap: 150 });

    const response = await handleHealth(healthRequest({ headers: { Origin: PAGE_ORIGIN } }), h.service);

    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({
      ok: true,
      service: "dev-tech-digest-api",
      time: "2026-12-14T16:02:11Z",
      briefings_today: 0,
      daily_cap: 150,
      pastes_today: 0,
      paste_seconds_today: 0,
    });
    expect(response.headers.get("Access-Control-Allow-Origin")).toBe(PAGE_ORIGIN);
    expect(h.kv.writes).toBe(0);
  });

  it("counts the briefings that reached the model", async () => {
    const h = harness({ ai: new FakeAi(chatResult({ picks: [], skip: "" })) });
    await handleBriefing(briefingRequest({ profile: PROFILE }), h.service, h.waitUntil);
    await handleBriefing(briefingRequest({ profile: PROFILE }), h.service, h.waitUntil); // a cache hit

    const body = (await (await handleHealth(healthRequest(), h.service)).json()) as Record<string, unknown>;

    expect(body.briefings_today).toBe(1);
  });

  it("says unavailable when the service is not set up or KV cannot be read", async () => {
    const unconfigured = await handleHealth(healthRequest(), harness({ problem: "missing or malformed: CACHE binding" }).service);
    const broken = harness();
    broken.kv.get = () => Promise.reject(new Error("KV GET failed: 500"));
    const unreadable = await handleHealth(healthRequest(), broken.service);

    for (const response of [unconfigured, unreadable]) {
      expect(response.status).toBe(503);
      expect(await response.json()).toMatchObject({ ok: false, reason: "unavailable" });
    }
  });

  it("only answers GET", async () => {
    const response = await handleHealth(healthRequest({ method: "DELETE" }), harness().service);
    expect(response.status).toBe(405);
  });
});
