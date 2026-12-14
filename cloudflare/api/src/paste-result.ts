/** The workflow alone can replace a pending record. This endpoint never sends CORS headers. */

import { json } from "./http";
import { failed, parseResult, queryId, readJson } from "./paste-store";
import type { Service } from "./service";

function reply(status: number): Response {
  if (status === 204) return new Response(null, { status, headers: { "Cache-Control": "no-store" } });
  return json({ ok: false }, status, {});
}

export async function handlePasteResult(request: Request, service: Service): Promise<Response> {
  const { paste } = service;
  try {
    if (!(await paste.authorized(request))) return reply(401);
    if (request.method !== "POST") return reply(405);
    const id = queryId(request);
    if (!id) return reply(400);

    const data = await readJson(request, 32 * 1024);
    return await paste.store.update(() => report(service, id, data));
  } catch {
    service.log({ event: "paste_result", reason: "service_error" });
    return reply(503);
  }
}

async function report(service: Service, id: string, data: unknown): Promise<Response> {
  const { paste } = service;
  const now = service.now();
  const entry = await paste.store.read(id, now);
  const result = parseResult(data, id, paste.limits.perVideo);
  // The runner may hit a location that has not seen the pending write yet. Ask it to retry.
  if (!entry) return reply(result ? 503 : 400);
  // A retry after a lost response must never refund the reservation twice or overwrite a result.
  if (entry.state !== "pending") return reply(result ? 204 : 400);

  if (!result || result.seconds_used > entry.reserved) {
    await paste.store.save(id, failed(now, entry.reserved), now);
    service.log({ event: "paste_result", id, reason: "invalid_result" });
    return reply(400);
  }
  if (result.finished_at < entry.started_at) return reply(400); // older run, keep waiting for this one

  // Store first. If the counter write fails, the answer survives and the full reservation stays.
  await paste.store.save(id, result, now);
  try {
    await paste.quota.settle(new Date(entry.started_at), entry.run, entry.reserved, result.seconds_used);
  } catch {
    service.log({ event: "paste_result", id, reason: "reservation_kept" });
  }
  service.log({ event: "paste_result", id, reason: result.state === "done" ? "done" : result.reason });
  return reply(204);
}
