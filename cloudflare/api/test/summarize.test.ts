import { describe, expect, it, vi } from "vitest";
import { handleBriefing } from "../src/briefing";
import worker from "../src/worker";
import { briefingRequest, chatResult, FakeAi, PAGE_ORIGIN, PROFILE } from "./fakes";
import { API, DAY, DONE, FAILED, ID, KEY, OTHER, setup, STARTED } from "./paste-fakes";

const pending = { ok: true, state: "pending", id: ID, started_at: STARTED, poll_after_seconds: 5 };
const unavailable = { ok: false, state: "unavailable", reason: "start_failed", message: expect.any(String) };

describe("one video from POST through polling to the next visitor", () => {
  it("reserves and marks pending before GitHub, dispatches just the id and returns the same card to both readers", async () => {
    const h = setup();
    let atDispatch;
    h.outside.github = () => {
      atDispatch = [h.usage(), JSON.parse(h.kv.entries.get(KEY)!)];
      return new Response(null, { status: 204 });
    };
    const response = await h.start();
    expect(response.status).toBe(202);
    expect(response.headers.get("Cache-Control")).toBe("no-store");
    expect(response.headers.get("Access-Control-Allow-Origin")).toBe(PAGE_ORIGIN);
    expect(await response.json()).toEqual(pending);
    expect(atDispatch).toEqual([{ started: 1, seconds: 2400 }, expect.objectContaining({ state: "pending" })]);
    expect(h.kv.ttls.get(KEY)).toBe(240);
    expect(h.kv.ttls.get(DAY)).toBe(172_800);
    const { url, init } = h.outside.dispatches[0]!;
    expect(url).toBe("https://api.github.com/repos/owner/repository/actions/workflows/paste.yml/dispatches");
    expect(init).toMatchObject({ method: "POST", redirect: "manual", signal: expect.any(AbortSignal) });
    expect(init.headers).toMatchObject({
      "User-Agent": expect.any(String), Authorization: `Bearer ${h.env.GITHUB_TOKEN}`, "Content-Type": "application/json",
    });
    expect(JSON.parse(String(init.body))).toEqual({ ref: "main", inputs: { video_id: ID } });

    h.advance(5);
    for (const repeat of [await h.poll(), await h.start()]) {
      expect(repeat.status).toBe(202);
      expect(await repeat.json()).toEqual(pending);
    }
    expect(h.kv.writes).toBe(2);

    h.advance(39);
    expect((await h.result()).status).toBe(204);
    const writes = h.kv.writes;
    for (const repeat of [await h.poll(), await h.start()]) {
      expect(repeat.status).toBe(200);
      expect(await repeat.json()).toEqual({ ok: true, state: "done", id: ID, video: DONE.video, finished_at: DONE.finished_at });
    }
    expect(h.kv.writes).toBe(writes);
    expect(h.kv.ttls.get(KEY)).toBe(2_592_000);
    expect(h.outside.dispatches).toHaveLength(1);
    expect(h.outside.fetches).toBe(1);
    expect((await h.poll(OTHER)).status).toBe(404);
  });

  it("does not start two runs for the same id during parallel requests on one Worker", async () => {
    const h = setup();
    const responses = await Promise.all([h.start(), h.start(), h.start()]);
    expect(responses.map((response) => response.status)).toEqual([202, 202, 202]);
    expect(h.outside.dispatches).toHaveLength(1);
    expect(h.usage()).toEqual({ started: 1, seconds: 2400 });
  });

  it.each(["q7Fm2KxLp0A", "Bc1TyU6iOp3", "Wt6YuI1oPa5"])("finds digest id %s including pending and failed", async (id) => {
    const h = setup({ MAX_PASTES_PER_DAY: 0 });
    const response = await h.start(id);
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ ok: true, state: "in_digest", id });
    expect(h.kv.writes + h.outside.dispatches.length).toBe(0);
  });

  it("checks a fresh digest before starting even if the briefing has a cached copy", async () => {
    const h = setup();
    await h.service.loadDigest();
    h.outside.digest = () => Response.json({ videos: [{ id: ID }] });
    expect(await (await h.start()).json()).toEqual({ ok: true, state: "in_digest", id: ID });
    h.outside.digest = () => new Response(null, { status: 503 });
    expect(await (await h.start(OTHER)).json()).toEqual(unavailable);
    expect(h.outside.dispatches).toHaveLength(0);
  });

  it("holds a failure for five minutes and counts down on POST and GET", async () => {
    const h = setup();
    await h.start();
    h.advance(44);
    await h.result(FAILED);
    expect(h.kv.ttls.get(KEY)).toBe(300);
    h.advance(29);
    for (const response of [await h.start(), await h.poll()]) {
      expect(response.status).toBe(200);
      expect(await response.json()).toEqual({
        ok: false, state: "failed", id: ID, reason: "live", message: FAILED.message, retry_after_seconds: 271,
      });
    }
    expect(h.outside.dispatches).toHaveLength(1);
    h.advance(271);
    expect((await h.poll()).status).toBe(404);
    expect((await h.start()).status).toBe(202);
    expect(h.outside.dispatches).toHaveLength(2);
  });

  it("GET never dispatches, for unknown ids or expired pending entries", async () => {
    const h = setup();
    const response = await h.poll();
    expect(response.status).toBe(404);
    expect(await response.json()).toEqual({ ok: false, state: "unknown", reason: "unknown", message: expect.any(String) });
    expect(h.kv.writes + h.outside.fetches + h.outside.dispatches.length).toBe(0);
    await h.start();
    h.advance(239);
    expect((await h.poll()).status).toBe(202);
    h.advance(1);
    expect((await h.poll()).status).toBe(404);
    expect(h.usage()).toEqual({ started: 1, seconds: 2400 });
    expect(h.outside.dispatches).toHaveLength(1);
    expect((await h.start()).status).toBe(202);
    expect(h.usage()).toEqual({ started: 2, seconds: 4800 });
  });
});

describe("the browser boundary", () => {
  it.each(["GET", "POST"])("allows %s preflight and refuses a foreign origin before any work", async (method) => {
    const h = setup();
    const url = `${API}/summarize?id=${ID}`;
    const preflight = (Origin: string) => h.summarize(new Request(url, {
      method: "OPTIONS", headers: { Origin, "Access-Control-Request-Method": method },
    }));
    const good = await preflight(PAGE_ORIGIN);
    expect(good.status).toBe(204);
    expect(good.headers.get("Access-Control-Allow-Origin")).toBe(PAGE_ORIGIN);
    expect(good.headers.get("Access-Control-Allow-Methods")).toContain(method);
    expect(good.headers.get("Access-Control-Allow-Headers")).toBe("Content-Type");
    const foreign = { Origin: PAGE_ORIGIN + ".elsewhere.example" };
    expect((await preflight(foreign.Origin)).headers.has("Access-Control-Allow-Origin")).toBe(false);
    const bad = await h.summarize(new Request(url, { method, headers: foreign }));
    expect(bad.status).toBe(403);
    expect(bad.headers.has("Access-Control-Allow-Origin")).toBe(false);
    expect(await bad.json()).toMatchObject({ ok: false, reason: "bad_request", state: "invalid" });
    expect(h.kv.reads + h.outside.fetches + h.outside.dispatches.length).toBe(0);
  });

  it("allows JSON from curl and accepts exactly 256 bytes", async () => {
    const h = setup();
    const response = await h.send(JSON.stringify({ id: OTHER }).padEnd(256), { "Content-Type": "application/json; charset=utf-8" });
    expect(response.status).toBe(202);
    expect(response.headers.has("Access-Control-Allow-Origin")).toBe(false);
    expect(h.outside.dispatches).toHaveLength(1);
  });

  it.each(["", "../x", "0123456789ab", "https://youtu.be/" + ID, ID + "\n", "a".repeat(10) + "ü", '"; rm -rf /"'])(
    "refuses invalid id %j on GET and POST", async (id) => {
      const h = setup();
      for (const response of [await h.start(id), await h.poll(id)]) {
        expect(response.status).toBe(400);
        expect(response.headers.get("Cache-Control")).toBe("no-store");
        expect(response.headers.get("Access-Control-Allow-Origin")).toBe(PAGE_ORIGIN);
        expect(await response.json()).toEqual({ ok: false, state: "invalid", reason: "bad_request", message: expect.any(String) });
      }
      expect(h.kv.reads + h.outside.fetches + h.outside.dispatches.length).toBe(0);
    },
  );

  it("checks method, body, type and byte length even with a false Content-Length", async () => {
    const h = setup();
    const url = `${API}/summarize`;
    expect((await h.summarize(new Request(url, { method: "PUT" }))).status).toBe(405);
    for (const response of [
      await h.summarize(new Request(url)), await h.summarize(new Request(`${url}?id=${ID}&id=${OTHER}`)),
      await h.start(12345678901), await h.send("not JSON"), await h.send([ID]), await h.send({}),
      await h.send({ id: ID }, { "Content-Type": "text/plain" }),
      await h.send({ id: ID }, { "Content-Length": "257" }),
      await h.send({ id: ID, extra: "ü".repeat(120) }, { "Content-Length": "8" }),
    ]) expect(response.status).toBe(400);
    expect(h.kv.reads + h.outside.fetches + h.outside.dispatches.length).toBe(0);
  });

  it("routes both new paths through the Worker", async () => {
    const h = setup();
    const fetch = vi.fn(async () => Response.json({ videos: [] }));
    vi.stubGlobal("fetch", fetch);
    const call = (path: string, method: string) => worker.fetch(
      new Request(`${API}/${path}?id=${ID}`, { method }) as never, h.env, {} as ExecutionContext,
    );
    try {
      const response = await call("summarize", "GET");
      expect(response.status).toBe(404);
      expect(await response.json()).toMatchObject({ state: "unknown" });
      expect((await call("paste-result", "POST")).status).toBe(401);
      expect(fetch).not.toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe("failures before a start", () => {
  it.each(["PASTE_TOKEN", "GITHUB_TOKEN"])("missing %s disables pastes but leaves briefing enabled", async (name) => {
    const ai = new FakeAi(chatResult({ picks: [], skip: "" }));
    const h = setup({ [name]: " ", AI: ai });
    for (const response of [await h.start(), await h.poll()]) {
      expect(response.status).toBe(503);
      expect(await response.json()).toEqual({ ...unavailable, reason: "not_configured" });
    }
    expect(h.kv.reads + h.outside.fetches + h.outside.dispatches.length).toBe(0);
    const response = await handleBriefing(briefingRequest({ profile: PROFILE }), h.service, () => {});
    expect(response.status).toBe(200);
    expect(ai.calls).toHaveLength(1);
  });

  it.each([{ GITHUB_REPO: "../x" }, { PASTE_WORKFLOW_FILE: "a.yml/../b.yml" }, { PASTE_MAX_VIDEO_SECONDS: "0" }])(
    "refuses an unsafe setting", async (env) => {
      const h = setup(env);
      expect(await (await h.start()).json()).toMatchObject({ reason: "not_configured" });
      expect(h.outside.dispatches).toHaveLength(0);
    },
  );

  it.each(["digest", "read", "write", "bad day", "bad entry"])("fails closed on %s problems", async (problem) => {
    const h = setup();
    if (problem === "digest") h.outside.digest = () => Response.json({ videos: "oops" });
    if (problem === "read") h.kv.failReads = true;
    if (problem === "write") h.kv.failWrites = true;
    if (problem === "bad day") h.kv.entries.set(DAY, '{"seconds":-1,"started":4}');
    if (problem === "bad entry") h.kv.entries.set(KEY, "{");
    const response = await h.start();
    expect(response.status).toBe(503);
    expect(await response.json()).toEqual(unavailable);
    expect(h.outside.dispatches).toHaveLength(0);
  });

  it.each([302, 401, 422, 503, "timeout"])("does not retry or disclose GitHub failure %s", async (status) => {
    const h = setup();
    h.outside.github = () => {
      if (typeof status === "string") throw new Error(`private ${h.env.GITHUB_TOKEN}`);
      return new Response("private response", { status });
    };
    const response = await h.send({ id: ID, title: "private title" });
    expect(response.status).toBe(503);
    const data = await response.json();
    expect(data).toEqual(unavailable);
    expect(h.outside.dispatches).toHaveLength(1);
    const output = JSON.stringify([data, h.logs, [...h.kv.entries]]);
    expect(output).not.toContain("private");
    expect(output).not.toContain(h.env.GITHUB_TOKEN!);
    expect(output).not.toContain(h.env.PASTE_TOKEN!);
  });
});
