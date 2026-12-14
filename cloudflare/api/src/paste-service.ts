/** The API Worker dispatches one workflow. Only the runner needs the model key. */

import type { KeyValueStore } from "./cache";
import { inDigest } from "./digest";
import { DATA_TIMEOUT_MS } from "./limits";
import { createPasteQuota } from "./paste-quota";
import { createPasteStore } from "./paste-store";
import type { Env } from "./service";

export interface PasteEnv {
  GITHUB_REPO?: string;
  PASTE_WORKFLOW_FILE?: string;
  MAX_PASTES_PER_DAY?: string | number;
  PASTE_SECONDS_PER_DAY?: string | number;
  PASTE_MAX_VIDEO_SECONDS?: string | number;
  GITHUB_TOKEN?: string;
  PASTE_TOKEN?: string;
}

type Fetch = (url: string, init: RequestInit) => Promise<Response>;
export type PasteService = ReturnType<typeof createPasteService>;

function limit(value: string | number | undefined, fallback: number): number {
  if (value === undefined) return fallback;
  const n = Number(value);
  return Number.isSafeInteger(n) && n >= 0 ? n : 0;
}

export function createPasteService(env: Env, kv: KeyValueStore, fetchFn: Fetch) {
  const repo = env.GITHUB_REPO?.trim() ?? "";
  const workflow = env.PASTE_WORKFLOW_FILE?.trim() ?? "";
  const token = env.GITHUB_TOKEN?.trim();
  const callbackToken = env.PASTE_TOKEN?.trim();
  const limits = {
    runs: limit(env.MAX_PASTES_PER_DAY, 12),
    seconds: limit(env.PASTE_SECONDS_PER_DAY, 6300),
    perVideo: limit(env.PASTE_MAX_VIDEO_SECONDS, 2400),
  };
  const configured = Boolean(
    token && callbackToken && env.CACHE && /^https:\/\//.test(env.DATA_URL ?? "") && limits.perVideo &&
    /^[A-Za-z0-9_-]+\/[A-Za-z0-9_-][A-Za-z0-9_.-]*$/.test(repo) &&
    /^[A-Za-z0-9_-][A-Za-z0-9_.-]*\.ya?ml$/.test(workflow),
  );

  return {
    configured,
    limits,
    quota: createPasteQuota(kv, limits),
    store: createPasteStore(kv),
    inDigest: (id: string) => inDigest(fetchFn, env.DATA_URL ?? "", DATA_TIMEOUT_MS, id),
    authorized: (request: Request) => authorized(request, callbackToken),
    async dispatch(id: string): Promise<boolean> {
      if (!configured) return false;
      const url = `https://api.github.com/repos/${repo}/actions/workflows/${workflow}/dispatches`;
      const response = await fetchFn(url, {
        method: "POST",
        redirect: "manual", // never forward the token elsewhere
        signal: AbortSignal.timeout(10_000),
        headers: {
          Accept: "application/vnd.github+json",
          Authorization: `Bearer ${token}`,
          "Content-Type": "application/json",
          "X-GitHub-Api-Version": "2022-11-28",
          "User-Agent": "dev-tech-digest-api",
        },
        body: JSON.stringify({ ref: "main", inputs: { video_id: id } }),
      });
      return response.ok;
    },
  };
}

/** Web Crypto verifies a fixed-size HMAC in constant time. No prefix or token comparison in JS. */
async function authorized(request: Request, secret: string | undefined): Promise<boolean> {
  if (!secret) return false;
  const bytes = new TextEncoder();
  const algorithm = { name: "HMAC", hash: "SHA-256" };
  const key = await crypto.subtle.importKey("raw", bytes.encode(secret), algorithm, false, ["sign", "verify"]);
  const expected = await crypto.subtle.sign("HMAC", key, bytes.encode(`Bearer ${secret}`));
  return crypto.subtle.verify("HMAC", key, expected, bytes.encode(request.headers.get("Authorization") ?? ""));
}
