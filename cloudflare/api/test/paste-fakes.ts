/** A fake clock, GitHub dispatch, digest, model and KV. All requests stay in this process. */

import { handleHealth } from "../src/health";
import { handlePasteResult } from "../src/paste-result";
import { createService, type Env } from "../src/service";
import { handleSummarize } from "../src/summarize";
import { FakeAi, FakeKv, MODEL, NOW, PAGE_ORIGIN, sampleData } from "./fakes";

export const ID = "Tn6-PIqc4UM";
export const OTHER = "-kQf7sUyjQ_";
export const KEY = `paste:v1:${ID}`;
export const DAY = "paste-day:v1:2026-12-14";
export const API = "https://api.example/api";
export const DATA = "https://digest.example/data/videos.json";
export const STARTED = "2026-12-14T16:02:11Z";
export const DONE = {
  schema_version: 1,
  state: "done",
  video: { id: ID, title: "React", summary_status: "ok", summary_mode: "video", summary: { tldr: "A takeaway." } },
  seconds_used: 128,
  finished_at: "2026-12-14T16:02:55Z",
};
export const FAILED = {
  schema_version: 1,
  state: "failed",
  reason: "live",
  message: "This video is live or has not started yet. Try again when it has ended.",
  seconds_used: 0,
  finished_at: DONE.finished_at,
};

function post(url: string, value: unknown, headers: Record<string, string>) {
  return new Request(url, {
    method: "POST",
    body: typeof value === "string" ? value : JSON.stringify(value),
    headers: { "Content-Type": "application/json", ...headers },
  });
}

export function setup(options: Partial<Env> = {}) {
  const kv = new FakeKv();
  const env = {
    AI: new FakeAi(), CACHE: kv, AI_MODEL: MODEL, ALLOWED_ORIGINS: PAGE_ORIGIN, DATA_URL: DATA,
    GITHUB_REPO: "owner/repository", PASTE_WORKFLOW_FILE: "paste.yml",
    GITHUB_TOKEN: crypto.randomUUID(), PASTE_TOKEN: crypto.randomUUID(), ...options,
  };
  const outside = {
    digest: () => Response.json(sampleData()),
    github: () => new Response(null, { status: 204 }),
    fetches: 0,
    dispatches: [] as Array<{ url: string; init: RequestInit }>,
  };
  const service = createService(env, async (url, init) => {
    if (url === DATA) {
      outside.fetches += 1;
      return outside.digest();
    }
    outside.dispatches.push({ url, init });
    return outside.github();
  });
  const logs: Array<Record<string, unknown>> = [];
  let time = NOW.getTime();
  service.now = () => new Date(time);
  service.log = (line) => logs.push(line);
  const summarize = (req: Request) => handleSummarize(req, service);
  const callback = (req: Request) => handlePasteResult(req, service);
  return {
    service, kv, outside, env, logs, callback, summarize,
    setTime: (iso: string) => { time = Date.parse(iso); },
    advance: (seconds: number) => { time += seconds * 1000; },
    start: (id: unknown = ID) => summarize(post(`${API}/summarize`, { id }, { Origin: PAGE_ORIGIN })),
    send: (value: unknown, headers: Record<string, string> = {}) =>
      summarize(post(`${API}/summarize`, value, headers)),
    poll: (id = ID) =>
      summarize(new Request(`${API}/summarize?id=${encodeURIComponent(id)}`, { headers: { Origin: PAGE_ORIGIN } })),
    result: (data: unknown = DONE, id = ID, authorization = `Bearer ${env.PASTE_TOKEN}`) =>
      callback(post(`${API}/paste-result?id=${encodeURIComponent(id)}`, data, { Authorization: authorization })),
    health: async () => (await handleHealth(new Request(`${API}/health`), service)).json(),
    usage: (key = DAY) => JSON.parse(kv.entries.get(key) ?? "null"),
  };
}
