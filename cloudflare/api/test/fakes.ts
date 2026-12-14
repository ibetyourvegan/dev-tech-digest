/** Fakes for the three outside things the API touches: the data file, Workers AI and KV. */

// The sample data of the pipeline's own tests: 14 videos, 11 with a finished summary.
import sample from "../../../tests/fixtures/sample-data/videos.json";
import type { KeyValueStore } from "../src/cache";
import { createDigestLoader, type Digest, parseDigest } from "../src/digest";
import type { AiBinding } from "../src/model";
import { createPasteService } from "../src/paste-service";
import { createDailyCounter } from "../src/quota";
import type { Service } from "../src/service";

/** A fresh copy on every call, so a test can damage it without touching the others. */
export function sampleData(): { videos: Array<Record<string, any>>; updated_at: string } {
  return structuredClone(sample);
}

export function sampleDigest(): Digest {
  return parseDigest(sampleData());
}

export const PAGE_ORIGIN = "https://digest.example";
export const MODEL = "@cf/test/model";
export const NOW = new Date("2026-12-14T16:02:11.480Z");

export class FakeKv implements KeyValueStore {
  readonly entries = new Map<string, string>();
  readonly ttls = new Map<string, number | undefined>();
  reads = 0;
  writes = 0;
  failWrites = false;
  failReads = false;

  async get(key: string): Promise<string | null> {
    if (this.failReads) throw new Error("KV GET failed: 500 Internal Server Error");
    this.reads += 1;
    return this.entries.get(key) ?? null;
  }

  async put(key: string, value: string, options?: { expirationTtl?: number }): Promise<void> {
    if (this.failWrites) throw new Error("KV PUT failed: 429 Too Many Requests");
    this.writes += 1;
    this.entries.set(key, value);
    this.ttls.set(key, options?.expirationTtl);
  }
}

type Answer = unknown | Error | (() => Promise<unknown>);

/** Answers from a queue, in order, and remembers every call. */
export class FakeAi implements AiBinding {
  readonly calls: Array<{ model: string; input: Record<string, any> }> = [];
  private readonly answers: Answer[];

  constructor(...answers: Answer[]) {
    this.answers = answers;
  }

  async run(model: string, input: Record<string, unknown>): Promise<unknown> {
    this.calls.push({ model, input });
    if (this.answers.length === 0) throw new Error("the test did not expect another model call");
    const answer = this.answers.shift();
    if (answer instanceof Error) throw answer;
    if (typeof answer === "function") return answer();
    return answer;
  }
}

/** A model result in the OpenAI chat shape, as the default model returns it. */
export function chatResult(answer: unknown) {
  return {
    choices: [{ index: 0, message: { role: "assistant", content: JSON.stringify(answer) } }],
    usage: { prompt_tokens: 4800, completion_tokens: 210 },
  };
}

export interface Harness {
  service: Service;
  kv: FakeKv;
  ai: FakeAi;
  logs: Array<Record<string, unknown>>;
  dataFetches: () => number;
  /** Promises handed to waitUntil. Await them to see what is stored after the response. */
  background: Promise<unknown>[];
  waitUntil: (promise: Promise<unknown>) => void;
}

export function harness(
  options: { ai?: FakeAi; data?: unknown | Error; dailyCap?: number; problem?: string } = {},
): Harness {
  const kv = new FakeKv();
  const ai = options.ai ?? new FakeAi();
  const logs: Array<Record<string, unknown>> = [];
  const background: Promise<unknown>[] = [];
  const dailyCap = options.dailyCap ?? 150;
  const data = options.data ?? sampleData();
  let fetches = 0;
  const fetchData = async (): Promise<Response> => {
    fetches += 1;
    if (data instanceof Error) throw data;
    return Response.json(data);
  };

  const service: Service = {
    allowedOrigins: [PAGE_ORIGIN],
    problem: options.problem ?? null,
    ai,
    kv,
    model: MODEL,
    schemaStyle: "openai",
    dailyCap,
    loadDigest: createDigestLoader(fetchData, "https://data.example/videos.json", {
      ttlMs: 60_000,
      staleMs: 3_600_000,
      timeoutMs: 1_000,
    }),
    counter: createDailyCounter(kv, dailyCap),
    paste: createPasteService({}, kv, fetchData),
    now: () => NOW,
    log: (line) => logs.push(line),
  };
  return {
    service,
    kv,
    ai,
    logs,
    background,
    dataFetches: () => fetches,
    waitUntil: (promise) => background.push(promise),
  };
}

export const PROFILE = "Backend developer moving into AI agents. I use Python and Claude Code. Short on time.";

export function briefingRequest(body: unknown, headers: Record<string, string> = {}): Request {
  return new Request("https://api.example/api/briefing", {
    method: "POST",
    headers: { "Content-Type": "application/json", Origin: PAGE_ORIGIN, ...headers },
    body: typeof body === "string" ? body : JSON.stringify(body),
  });
}
