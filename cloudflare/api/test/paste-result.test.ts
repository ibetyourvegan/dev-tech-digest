import { describe, expect, it } from "vitest";
import { PAGE_ORIGIN } from "./fakes";
import { API, DAY, DONE, FAILED, ID, KEY, OTHER, setup } from "./paste-fakes";

describe("POST /api/paste-result", () => {
  it("authenticates before parsing, gives no detail and never allows browser access", async () => {
    const h = setup();
    await h.start();
    const reads = h.kv.reads;
    const token = h.env.PASTE_TOKEN!;
    for (const header of ["", "Bearer", token, "Bearer " + token.slice(1), "Bearer " + token + "0",
      "Basic " + token, "Bearer " + h.env.GITHUB_TOKEN, "Bearer " + crypto.randomUUID()]) {
      const response = await h.result(DONE, ID, header);
      expect(response.status).toBe(401);
      expect(response.headers.has("Access-Control-Allow-Origin")).toBe(false);
      expect(response.headers.get("Cache-Control")).toBe("no-store");
      expect(await response.json()).toEqual({ ok: false });
    }
    const preflight = await h.callback(new Request(`${API}/paste-result`, { method: "OPTIONS", headers: { Origin: PAGE_ORIGIN } }));
    expect(preflight.status).toBe(401);
    expect(preflight.headers.has("Access-Control-Allow-Origin")).toBe(false);
    expect(h.kv.reads).toBe(reads);
    expect(h.kv.writes).toBe(2);

    const ok = await h.result();
    expect(ok.status).toBe(204);
    expect(ok.headers.has("Access-Control-Allow-Origin")).toBe(false);
    expect(ok.headers.get("Cache-Control")).toBe("no-store");
    expect(await ok.text()).toBe("");
    expect(JSON.stringify(h.logs)).not.toContain(token);
    expect(JSON.stringify(h.logs)).not.toContain(DONE.video.summary.tldr);
  });

  it("cannot authenticate against a missing secret", async () => {
    const h = setup({ PASTE_TOKEN: undefined });
    expect((await h.result()).status).toBe(401);
    expect(h.kv.reads + h.kv.writes).toBe(0);
  });

  it("checks the method and query id before touching the store", async () => {
    const h = setup();
    const headers = { Authorization: `Bearer ${h.env.PASTE_TOKEN}` };
    const url = `${API}/paste-result?id=${ID}`;
    expect((await h.callback(new Request(url, { headers }))).status).toBe(405);
    expect((await h.callback(new Request(url + "&id=" + ID, { headers, method: "POST" }))).status).toBe(400);
    expect((await h.result(DONE, "../x")).status).toBe(400);
    expect(h.kv.reads + h.kv.writes).toBe(0);
  });

  it("rejects a result for another id, marks just this request failed and keeps the reservation", async () => {
    const h = setup();
    await h.start();
    const response = await h.result({ ...DONE, video: { ...DONE.video, id: OTHER } });
    expect(response.status).toBe(400);
    expect(response.headers.has("Access-Control-Allow-Origin")).toBe(false);
    expect(await (await h.poll()).json()).toMatchObject({ ok: false, state: "failed", reason: "error", id: ID });
    expect((await h.poll(OTHER)).status).toBe(404);
    expect(h.usage()).toEqual({ started: 1, seconds: 2400 });
    expect(h.kv.ttls.get(KEY)).toBe(300);
  });

  it.each([
    "{garbage", null, [], {}, { ...DONE, schema_version: 2 }, { ...DONE, state: "pending" },
    { ...DONE, finished_at: "now" }, { ...DONE, video: null },
    { ...DONE, video: { ...DONE.video, summary_status: "pending" } },
    { ...DONE, video: { ...DONE.video, summary: null } },
    { ...DONE, video: { ...DONE.video, summary: { tldr: " " } } },
    { ...DONE, video: { ...DONE.video, summary: { tldr: 42 } } },
    { ...FAILED, reason: "constructor" }, { ...FAILED, reason: "wrong" }, { ...FAILED, message: null },
    ...[-1, 0.1, 2401, true, "15", null].map((seconds_used) => ({ ...DONE, seconds_used })),
    JSON.stringify(DONE).padEnd(32_769),
  ])("turns a damaged callback into a safe five minute failure (%#)", async (bad) => {
    const h = setup();
    await h.start();
    expect((await h.result(bad)).status).toBe(400);
    expect(await (await h.start()).json()).toEqual({
      ok: false, state: "failed", id: ID, reason: "error", message: expect.any(String), retry_after_seconds: 300,
    });
    expect(h.outside.dispatches).toHaveLength(1);
    expect(h.usage().seconds).toBe(2400);
  });

  it("accepts exactly 32 KiB and the full reservation", async () => {
    const h = setup();
    await h.start();
    expect((await h.result(JSON.stringify({ ...DONE, seconds_used: 2400 }).padEnd(32_768))).status).toBe(204);
    expect(await (await h.poll()).json()).toMatchObject({ state: "done" });
    expect(h.usage()).toEqual({ started: 1, seconds: 2400 });
  });

  it.each(["not_found", "live", "unavailable", "busy", "quota", "not_configured", "error"])(
    "accepts %s and uses the public message, never raw provider text", async (reason) => {
      const h = setup();
      await h.start();
      const response = await h.result({ ...FAILED, reason, message: "private details" });
      expect(response.status).toBe(204);
      const data = await (await h.poll()).json();
      expect(data).toMatchObject({ reason, state: "failed", message: expect.any(String) });
      expect(JSON.stringify([data, h.logs, [...h.kv.entries]])).not.toContain("private details");
      expect(h.usage()).toEqual({ started: 1, seconds: 0 });
    },
  );

  it("never overwrites a final answer or gives a second refund on replay", async () => {
    const h = setup();
    await h.start();
    await h.start(OTHER);
    const old = h.kv.entries.get(KEY)!;
    await h.result();
    const writes = h.kv.writes;
    expect((await h.result()).status).toBe(204);
    expect((await h.result(FAILED)).status).toBe(204);
    expect((await h.result("broken")).status).toBe(400);
    h.kv.entries.set(KEY, old); // a stale read of the previous pending state
    expect((await h.result()).status).toBe(204);
    expect(h.usage()).toEqual({ started: 2, seconds: 2528 });
    expect(h.kv.writes).toBe(writes);
    expect(await (await h.poll()).json()).toMatchObject({ state: "done" });
  });

  it("reads a finished card across instances and expires it after 30 days", async () => {
    const first = setup();
    await first.start();
    first.advance(44);
    await first.result();
    const other = setup();
    other.kv.entries.set(KEY, first.kv.entries.get(KEY)!);
    other.advance(44 + 30 * 86400 - 1);
    expect(await (await other.start()).json()).toMatchObject({ state: "done", id: ID });
    expect(other.outside.dispatches).toHaveLength(0);
    other.advance(1);
    expect((await other.poll()).status).toBe(404);
    expect((await other.start()).status).toBe(202);
    expect(other.outside.dispatches).toHaveLength(1);
  });

  it("keeps the reservation if saving the result fails and allows a retry", async () => {
    const h = setup();
    await h.start();
    h.kv.failWrites = true;
    expect((await h.result()).status).toBe(503);
    expect(h.usage().seconds).toBe(2400);
    expect((await h.poll()).status).toBe(202);
    h.kv.failWrites = false;
    expect((await h.result()).status).toBe(204);
    expect(h.usage().seconds).toBe(128);
  });

  it("keeps the answer and full charge when only the counter write fails", async () => {
    const h = setup();
    await h.start();
    const put = h.kv.put.bind(h.kv);
    h.kv.put = async (key, value, options) => {
      if (key === DAY) throw new Error("private KV error");
      return put(key, value, options);
    };
    expect((await h.result()).status).toBe(204);
    expect(h.usage().seconds).toBe(2400);
    expect(await (await h.poll()).json()).toMatchObject({ state: "done" });
    expect(JSON.stringify(h.logs)).not.toContain("private");
  });

  it("asks the runner to retry if pending is not visible, and ignores results older than a new run", async () => {
    const h = setup();
    expect((await h.result()).status).toBe(503);
    expect(h.kv.writes).toBe(0);
    await h.start();
    h.advance(245);
    await h.start();
    expect((await h.result()).status).toBe(400);
    expect((await h.poll()).status).toBe(202);
    expect(h.usage()).toEqual({ started: 2, seconds: 4800 });
  });
});
