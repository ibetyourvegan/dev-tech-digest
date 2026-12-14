/** Small text helpers shared by the request check, the prompt and the answer check. */

/** Trim and turn every run of whitespace (line breaks included) into one space. */
export function tidy(value: unknown): string {
  return typeof value === "string" ? value.split(/\s+/).filter(Boolean).join(" ") : "";
}

/** Length in characters as a person counts them: an emoji is one, not two. */
export function length(text: string): number {
  return [...text].length;
}

/** Cut at `limit` characters and mark the cut. */
export function clip(text: string, limit: number): string {
  const chars = [...text];
  return chars.length <= limit ? text : `${chars.slice(0, limit - 4).join("").trimEnd()} ...`;
}

/**
 * A provider's error text for the log, unless it repeats part of `secret`.
 *
 * Error texts normally name codes and fields, not values. Should one ever echo the request, the
 * whole text is withheld rather than trimmed, because a cut-off or re-escaped echo would slip
 * past an exact comparison. Letters and digits are compared, in runs of 16.
 */
export function safeForLog(message: string, secret: string): string {
  const flat = (text: string) => text.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "");
  const haystack = flat(message);
  const needle = flat(secret);
  const run = Math.min(needle.length, 16);
  let echoed = run === 0 && secret !== "" && message.includes(secret);
  for (let start = 0; run > 0 && !echoed && start + run <= needle.length; start += 1) {
    echoed = haystack.includes(needle.slice(start, start + run));
  }
  return echoed ? "[withheld: the text repeats the request]" : message.slice(0, 160);
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
