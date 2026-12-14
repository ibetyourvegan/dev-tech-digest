/**
 * The Worker's entry point.
 *
 *   POST /api/briefing   one personal briefing (briefing.ts)
 *   POST /api/summarize  look up a video or start one summary
 *   GET  /api/summarize  check progress
 *   POST /api/paste-result  receive a result from the workflow
 *   GET  /api/health     is the service set up, and how much of today's allowance is used (health.ts)
 *
 * The page at "/" is a static file (public/index.html). Cloudflare serves it before this code runs.
 */

import { handleBriefing } from "./briefing";
import { handleHealth } from "./health";
import { failure } from "./http";
import { serviceFor } from "./instance";
import { handleSummarize } from "./summarize";
import { handlePasteResult } from "./paste-result";
import type { Env } from "./service";

export default {
  async fetch(request: Request, env: Env, context: ExecutionContext): Promise<Response> {
    const { pathname } = new URL(request.url);
    if (pathname === "/api/briefing") {
      return handleBriefing(request, serviceFor(env), (promise) => context.waitUntil(promise));
    }
    if (pathname === "/api/health") return handleHealth(request, serviceFor(env));
    if (pathname === "/api/summarize") return handleSummarize(request, serviceFor(env));
    if (pathname === "/api/paste-result") return handlePasteResult(request, serviceFor(env));
    return failure("bad_request", "There is nothing at this address.", {}, 404);
  },
} satisfies ExportedHandler<Env>;
