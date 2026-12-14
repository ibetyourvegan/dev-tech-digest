import { describe, expect, it } from "vitest";
import type { Env } from "../src/settings";
import { tick } from "../src/tick";

const NOW = new Date("2026-12-14T16:00:00Z");
const TOKEN = "test-token-not-a-real-one";
const ENV: Env = {
  GITHUB_REPO: "octo-org/octo-repo",
  WORKFLOW_FILE: "digest.yml",
  GIT_REF: "main",
  MAX_AGE_MINUTES: "58",
  GITHUB_TOKEN: TOKEN,
};

interface Call {
  url: string;
  init: RequestInit;
}

/** A fake fetch that answers from a queue and remembers what it was asked. */
function fakeGitHub(...answers: Array<Response | Error>) {
  const calls: Call[] = [];
  const fetchFn = async (url: string, init: RequestInit): Promise<Response> => {
    calls.push({ url, init });
    const answer = answers.shift();
    if (answer === undefined) throw new Error("the test did not expect another request");
    if (answer instanceof Error) throw answer;
    return answer;
  };
  return { fetchFn, calls };
}

function runsResponse(...minutesAgo: number[]): Response {
  const workflow_runs = minutesAgo.map((minutes) => ({
    event: "workflow_dispatch",
    status: "completed",
    created_at: new Date(NOW.getTime() - minutes * 60_000).toISOString(),
  }));
  return Response.json({ total_count: workflow_runs.length, workflow_runs });
}

const header = (call: Call | undefined, name: string) => new Headers(call?.init.headers).get(name);

describe("tick", () => {
  it("lists the runs and stays silent when the last run is fresh", async () => {
    const github = fakeGitHub(runsResponse(20));

    const outcome = await tick(ENV, github.fetchFn, NOW);

    expect(outcome).toEqual({ event: "tick", decision: "skipped", reason: "fresh", age_minutes: 20 });
    expect(github.calls).toHaveLength(1);
    expect(github.calls[0]?.url).toBe(
      "https://api.github.com/repos/octo-org/octo-repo/actions/workflows/digest.yml/runs?per_page=20",
    );
    expect(github.calls[0]?.init.method).toBe("GET");
  });

  it("starts the workflow on the configured ref when a run is due", async () => {
    const github = fakeGitHub(runsResponse(61), new Response(null, { status: 204 }));

    const outcome = await tick(ENV, github.fetchFn, NOW);

    expect(outcome).toEqual({ event: "tick", decision: "dispatched", reason: "stale", age_minutes: 61 });
    expect(github.calls).toHaveLength(2);
    expect(github.calls[1]?.url).toBe(
      "https://api.github.com/repos/octo-org/octo-repo/actions/workflows/digest.yml/dispatches",
    );
    expect(github.calls[1]?.init.method).toBe("POST");
    expect(github.calls[1]?.init.body).toBe('{"ref":"main"}');
  });

  it("sends the token only to api.github.com, never follows a redirect, and names itself", async () => {
    const github = fakeGitHub(runsResponse(), new Response(null, { status: 204 }));

    await tick(ENV, github.fetchFn, NOW);

    for (const call of github.calls) {
      expect(new URL(call.url).origin).toBe("https://api.github.com");
      expect(header(call, "authorization")).toBe(`Bearer ${TOKEN}`);
      expect(header(call, "user-agent")).toBe("dev-tech-digest-scheduler");
      expect(call.init.redirect).toBe("manual");
    }
  });

  it("makes no request at all when a setting is missing, and names it", async () => {
    const github = fakeGitHub();

    const outcome = await tick({ ...ENV, GITHUB_TOKEN: undefined, GITHUB_REPO: "not a repo" }, github.fetchFn, NOW);

    expect(outcome).toMatchObject({ decision: "failed", reason: "misconfigured" });
    expect(outcome.detail).toContain("GITHUB_REPO");
    expect(outcome.detail).toContain("GITHUB_TOKEN");
    expect(github.calls).toHaveLength(0);
  });

  it("falls back to 58 minutes when MAX_AGE_MINUTES is unreadable", async () => {
    const env = { ...ENV, MAX_AGE_MINUTES: "soon" };
    expect(await tick(env, fakeGitHub(runsResponse(57)).fetchFn, NOW)).toMatchObject({ decision: "skipped" });
    const due = fakeGitHub(runsResponse(58), new Response(null, { status: 204 }));
    expect(await tick(env, due.fetchFn, NOW)).toMatchObject({ decision: "dispatched" });
  });

  describe("failures are told apart in the log", () => {
    const cases: Array<[string, Response | Error, string, number | undefined]> = [
      ["a rejected token", new Response("{}", { status: 401 }), "auth_rejected", 401],
      ["a token without permission", new Response("{}", { status: 403 }), "auth_rejected", 403],
      ["a missing workflow", new Response("{}", { status: 404 }), "workflow_not_found", 404],
      [
        "the primary rate limit",
        new Response("{}", { status: 403, headers: { "x-ratelimit-remaining": "0" } }),
        "rate_limited",
        403,
      ],
      [
        "the secondary rate limit",
        new Response("{}", { status: 429, headers: { "retry-after": "60" } }),
        "rate_limited",
        429,
      ],
      ["a GitHub outage", new Response("oops", { status: 503 }), "github_unavailable", 503],
      ["a redirect", new Response(null, { status: 301, headers: { location: "https://example.com/" } }), "unexpected_status", 301],
      ["no connection", new TypeError("fetch failed"), "github_unavailable", undefined],
    ];

    it.each(cases)("%s while listing", async (_name, answer, reason, status) => {
      const github = fakeGitHub(answer);

      const outcome = await tick(ENV, github.fetchFn, NOW);

      expect(outcome).toMatchObject({ decision: "failed", reason, step: "list", age_minutes: null });
      expect(outcome.http_status).toBe(status);
      expect(github.calls).toHaveLength(1); // nothing is dispatched after a failed list
    });

    it("a token that may read but not write fails at the dispatch step", async () => {
      const github = fakeGitHub(runsResponse(90), new Response("{}", { status: 403 }));

      const outcome = await tick(ENV, github.fetchFn, NOW);

      expect(outcome).toEqual({
        event: "tick",
        decision: "failed",
        reason: "auth_rejected",
        step: "dispatch",
        http_status: 403,
        age_minutes: 90,
      });
    });

    it("a ref that does not exist is a rejected dispatch", async () => {
      const github = fakeGitHub(runsResponse(90), new Response("{}", { status: 422 }));
      expect(await tick(ENV, github.fetchFn, NOW)).toMatchObject({ reason: "dispatch_rejected", step: "dispatch" });
    });
  });

  it("stays silent when the list is not JSON", async () => {
    const github = fakeGitHub(new Response("<html>maintenance</html>", { status: 200 }));

    const outcome = await tick(ENV, github.fetchFn, NOW);

    expect(outcome).toEqual({ event: "tick", decision: "skipped", reason: "bad_payload", age_minutes: null });
    expect(github.calls).toHaveLength(1);
  });

  it("never throws and never logs the token, even when an error message repeats it", async () => {
    const github = fakeGitHub(new Error(`socket closed while sending Bearer ${TOKEN}`));

    const outcome = await tick(ENV, github.fetchFn, NOW);

    expect(outcome.decision).toBe("failed");
    expect(JSON.stringify(outcome)).not.toContain(TOKEN);
    expect(outcome.detail).toContain("[token]");
  });
});
