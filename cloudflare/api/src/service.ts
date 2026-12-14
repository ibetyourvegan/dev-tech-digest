/**
 * The service as configured. Each Worker keeps its settings, digest cache and recent
 * counts and paste states in memory between requests.
 */

import type { KeyValueStore } from "./cache";
import { createDigestLoader, type DigestLoader } from "./digest";
import { parseOrigins } from "./http";
import { DATA_STALE_MS, DATA_TIMEOUT_MS, DATA_TTL_MS, DEFAULT_MAX_BRIEFINGS_PER_DAY } from "./limits";
import type { AiBinding, SchemaStyle } from "./model";
import { createPasteService, type PasteEnv, type PasteService } from "./paste-service";
import { createDailyCounter, type DailyCounter } from "./quota";

/** Bindings and vars from wrangler.toml. All optional here: a missing one is reported, not thrown. */
export interface Env extends PasteEnv {
  AI?: AiBinding;
  CACHE?: KeyValueStore;
  DATA_URL?: string;
  ALLOWED_ORIGINS?: string;
  AI_MODEL?: string;
  AI_SCHEMA_STYLE?: string;
  MAX_BRIEFINGS_PER_DAY?: string | number;
}

export interface Service {
  allowedOrigins: string[];
  /** Set when a binding or setting is missing. The service then answers "unavailable". */
  problem: string | null;
  ai: AiBinding;
  kv: KeyValueStore;
  model: string;
  schemaStyle: SchemaStyle;
  dailyCap: number;
  loadDigest: DigestLoader;
  counter: DailyCounter;
  paste: PasteService;
  now: () => Date;
  /** One structured line per request. Never receives the reader's text. */
  log: (line: Record<string, unknown>) => void;
}

type Fetch = (input: string, init: RequestInit) => Promise<Response>;

export function createService(env: Env, fetchFn: Fetch): Service {
  const missing: string[] = [];
  if (!env.AI) missing.push("AI binding");
  if (!env.CACHE) missing.push("CACHE binding");
  if (!/^https:\/\//.test(env.DATA_URL ?? "")) missing.push("DATA_URL");
  if (!(env.AI_MODEL ?? "").trim()) missing.push("AI_MODEL");

  const kv = env.CACHE ?? unboundStore;
  const dailyCap = readCap(env.MAX_BRIEFINGS_PER_DAY);
  return {
    allowedOrigins: parseOrigins(env.ALLOWED_ORIGINS),
    problem: missing.length > 0 ? `missing or malformed: ${missing.join(", ")}` : null,
    ai: env.AI ?? unboundModel,
    kv,
    model: (env.AI_MODEL ?? "").trim(),
    schemaStyle: env.AI_SCHEMA_STYLE === "workers-ai" ? "workers-ai" : "openai",
    dailyCap,
    loadDigest: createDigestLoader(fetchFn, env.DATA_URL ?? "", {
      ttlMs: DATA_TTL_MS,
      staleMs: DATA_STALE_MS,
      timeoutMs: DATA_TIMEOUT_MS,
    }),
    counter: createDailyCounter(kv, dailyCap),
    paste: createPasteService(env, kv, fetchFn),
    now: () => new Date(),
    log: (line) => console.log(JSON.stringify(line)),
  };
}

function readCap(value: string | number | undefined): number {
  const cap = Number(value);
  return Number.isFinite(cap) && cap >= 0 ? Math.floor(cap) : DEFAULT_MAX_BRIEFINGS_PER_DAY;
}

// Stand-ins for a missing binding. They are never reached: `problem` stops the request first.
const unboundStore: KeyValueStore = {
  get: () => Promise.reject(new Error("the CACHE binding is missing")),
  put: () => Promise.reject(new Error("the CACHE binding is missing")),
};
const unboundModel: AiBinding = {
  run: () => Promise.reject(new Error("the AI binding is missing")),
};
