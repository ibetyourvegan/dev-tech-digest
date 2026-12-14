/** JSON responses, CORS, and the one sentence a visitor reads for each kind of failure. */

export type FailureReason = "bad_request" | "quota" | "busy" | "unavailable";

const STATUS: Record<FailureReason, number> = { bad_request: 400, quota: 429, busy: 503, unavailable: 503 };

/** Written for the visitor. The page may show these as they are. */
export const MESSAGES = {
  quota: "Today's free AI allowance is used up. It resets at midnight UTC. Your matches below still work.",
  busy: "The AI model is busy right now. Try again in a minute.",
  no_data: "The briefing cannot read the digest data right now. Try again in a few minutes.",
  setup: "The briefing service is not set up correctly. A person has to fix its configuration.",
  trouble: "The briefing is unavailable right now. Try again in a few minutes.",
  too_large: "The request is too large. Shorten your profile and try again.",
  not_json: "Send the request as JSON (Content-Type: application/json).",
  method: "This address only answers POST requests.",
  origin: "This service only answers the Dev Tech Digest page.",
} as const;

/** Comma separated origins from the ALLOWED_ORIGINS setting. */
export function parseOrigins(value: string | undefined): string[] {
  return (value ?? "")
    .split(",")
    .map((origin) => origin.trim().replace(/\/+$/, ""))
    .filter(Boolean);
}

/**
 * CORS headers for one request. The origin is echoed only when it is on the list. There are no
 * credentials: the API uses no cookies.
 */
export function corsHeaders(origin: string | null, allowed: string[]): Record<string, string> {
  const headers: Record<string, string> = { Vary: "Origin" };
  if (origin !== null && allowed.includes(origin)) {
    headers["Access-Control-Allow-Origin"] = origin;
    headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS";
    headers["Access-Control-Allow-Headers"] = "Content-Type";
    headers["Access-Control-Max-Age"] = "86400";
  }
  return headers;
}

/**
 * A browser on another site: refused before any work is done. A request without an Origin
 * header (curl, a health check) is not a browser on another site and is let through.
 */
export function isForeignOrigin(origin: string | null, allowed: string[]): boolean {
  return origin !== null && !allowed.includes(origin);
}

export function json(body: unknown, status: number, cors: Record<string, string>): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
      "X-Content-Type-Options": "nosniff",
      ...cors,
    },
  });
}

export function failure(reason: FailureReason, message: string, cors: Record<string, string>, status?: number): Response {
  return json({ ok: false, reason, message }, status ?? STATUS[reason], cors);
}

/** The answer to an OPTIONS preflight. */
export function preflight(origin: string | null, allowed: string[]): Response {
  return new Response(null, { status: 204, headers: corsHeaders(origin, allowed) });
}

/**
 * Read the body as text, giving up as soon as it is larger than `maxBytes`. The declared length
 * is checked first, then the bytes are counted, because a header can lie.
 */
export async function readBody(request: Request, maxBytes: number): Promise<string | null> {
  if (Number(request.headers.get("content-length") ?? 0) > maxBytes) return null;
  if (request.body === null) return "";
  const reader = request.body.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > maxBytes) {
      await reader.cancel();
      return null;
    }
    chunks.push(value);
  }
  const bytes = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return new TextDecoder().decode(bytes);
}
