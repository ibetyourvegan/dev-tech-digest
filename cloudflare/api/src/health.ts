/** GET /api/health: is the service set up, and how much of today's allowance is used. */

import { timestamp } from "./briefing";
import { corsHeaders, failure, json, MESSAGES, preflight } from "./http";
import type { Service } from "./service";

export const SERVICE_NAME = "dev-tech-digest-api";

export async function handleHealth(request: Request, service: Service): Promise<Response> {
  const origin = request.headers.get("Origin");
  if (request.method === "OPTIONS") return preflight(origin, service.allowedOrigins);
  const cors = corsHeaders(origin, service.allowedOrigins);
  if (request.method !== "GET") return failure("bad_request", "This address only answers GET requests.", cors, 405);
  if (service.problem) return failure("unavailable", MESSAGES.setup, cors);
  try {
    const now = service.now();
    const pastes = await service.paste.quota.used(now);
    return json(
      {
        ok: true,
        service: SERVICE_NAME,
        time: timestamp(now),
        briefings_today: await service.counter.used(now),
        daily_cap: service.dailyCap,
        pastes_today: pastes.started,
        paste_seconds_today: pastes.seconds,
      },
      200,
      cors,
    );
  } catch {
    return failure("unavailable", MESSAGES.trouble, cors); // KV could not be read
  }
}
