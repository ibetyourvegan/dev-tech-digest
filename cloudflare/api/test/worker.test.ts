import { describe, expect, it } from "vitest";
import worker from "../src/worker";
import { PAGE_ORIGIN } from "./fakes";

// No bindings at all: enough to see which handler a path reaches, without a model or KV.
const env = { ALLOWED_ORIGINS: PAGE_ORIGIN };
const context = { waitUntil: () => {}, passThroughOnException: () => {} } as unknown as ExecutionContext;
const call = (path: string, init: RequestInit = {}) =>
  worker.fetch(new Request(`https://api.example${path}`, init) as never, env, context);

describe("the Worker's two addresses", () => {
  it("sends /api/health to the health check", async () => {
    const response = await call("/api/health");
    expect(response.status).toBe(503); // reached, and it reports the missing bindings
    expect(await response.json()).toMatchObject({ ok: false, reason: "unavailable" });
  });

  it("sends /api/briefing to the briefing, preflight included", async () => {
    const preflight = await call("/api/briefing", {
      method: "OPTIONS",
      headers: { Origin: PAGE_ORIGIN, "Access-Control-Request-Method": "POST" },
    });
    expect(preflight.status).toBe(204);
    expect(preflight.headers.get("Access-Control-Allow-Origin")).toBe(PAGE_ORIGIN);

    const wrongMethod = await call("/api/briefing");
    expect(wrongMethod.status).toBe(405);
  });

  it.each(["/api", "/api/briefing/", "/api/other", "/admin"])("answers 404 as JSON for %s", async (path) => {
    const response = await call(path);
    expect(response.status).toBe(404);
    expect(await response.json()).toMatchObject({ ok: false, reason: "bad_request" });
  });
});
