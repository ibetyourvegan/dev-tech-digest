/**
 * The Worker's entry point: two addresses, and "not found" for everything else.
 *
 *   POST /api/briefing   one personal briefing (briefing.ts)
 *   GET  /api/health     is the service set up, and how much of today's allowance is used (health.ts)
 *
 * The page at "/" is a static file (public/index.html). Cloudflare serves it before this code runs.
 */

import { handleBriefing } from "./briefing";
import { handleHealth } from "./health";
import { failure } from "./http";
import { serviceFor } from "./instance";
import type { Env } from "./service";

export default {
  async fetch(request: Request, env: Env, context: ExecutionContext): Promise<Response> {
    const { pathname } = new URL(request.url);
    if (pathname === "/api/briefing") {
      return handleBriefing(request, serviceFor(env), (promise) => context.waitUntil(promise));
    }
    if (pathname === "/api/health") return handleHealth(request, serviceFor(env));
    return failure("bad_request", "There is nothing at this address.", {}, 404);
  },
} satisfies ExportedHandler<Env>;
