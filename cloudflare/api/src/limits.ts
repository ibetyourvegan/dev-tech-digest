/**
 * Every number the service is designed around, in one place.
 *
 * The free tiers this has to live inside (checked against the Cloudflare docs, 14 Dec 2026):
 * - Workers AI: 10,000 neurons a day, reset at 00:00 UTC.
 * - KV: 1,000 writes and 100,000 reads a day.
 * - Pages Functions: 100,000 requests a day, 10 ms of CPU per request (waiting does not count).
 */

// ---- the request (contract: body at most 2 KB) ----------------------------------------------
export const MAX_BODY_BYTES = 2048;
export const MAX_PROFILE_CHARS = 400;
export const MAX_INTERESTS = 12;
export const MAX_INTEREST_CHARS = 40;
export const MAX_SAVED = 20;

// ---- the answer (contract) ------------------------------------------------------------------
export const MAX_HEADLINE_CHARS = 200;
export const MAX_WHY_CHARS = 240;
export const MAX_SKIP_CHARS = 200;
export const MAX_PICKS = 3;
export const MAX_MOMENTS = 3;

// ---- the prompt -----------------------------------------------------------------------------
/**
 * How many of the newest summarized videos the model chooses from.
 *
 * This is the number that sets the price of a briefing, because input tokens are most of it.
 * Measured on the real data (22 summarized videos): one video is about 1,000 characters in the
 * prompt, so 250 to 280 tokens. With the default model (9,091 neurons per million input tokens,
 * 27,273 per million output tokens):
 *
 *   typical  16 videos + rules + schema + a short profile   about 4,900 tokens in   44 neurons
 *            an answer of about 250 tokens                                            7 neurons
 *                                                                                    51 neurons
 *
 *   worst    every field at its size limit, counted at a
 *            pessimistic 3.6 characters per token             about 6,000 tokens in   55 neurons
 *            the longest answer allowed (400 tokens)                                  11 neurons
 *                                                                                    66 neurons
 *
 * 10,000 / 51 = 196 typical model calls a day, 10,000 / 66 = 151 worst-case ones. The daily
 * counter counts model calls, not briefings (a briefing is one call, or two when the first answer
 * could not be used), so the cap of 150 below holds even if every call of a day is the largest
 * possible one. With 20 videos the worst case would no longer fit (136 a day). The pace of the
 * ten channels is not measured yet: the first day's 25 videos were the backfill of a week.
 */
export const MAX_PROMPT_VIDEOS = 16;
/** Upper bound for the answer. A real answer is 150 to 250 tokens. */
export const MAX_OUTPUT_TOKENS = 400;

// ---- time -----------------------------------------------------------------------------------
/** The page is told a first answer can take about 20 seconds, so the model gets less than that. */
export const MODEL_TIMEOUT_MS = 18_000;
/** A second try is only started when the first one failed this early. */
export const RETRY_WINDOW_MS = 8_000;
export const DATA_TIMEOUT_MS = 8_000;
/** The parsed data file is reused for this long (the pipeline writes it once an hour). */
export const DATA_TTL_MS = 60_000;
/** If the data file cannot be refreshed, the last good copy is still used for this long. */
export const DATA_STALE_MS = 60 * 60_000;

// ---- KV -------------------------------------------------------------------------------------
/** Contract: an answer is kept for at most 24 hours. */
export const CACHE_TTL_SECONDS = 24 * 60 * 60;
/** The counter of a day is deleted by KV two days later. */
export const COUNTER_TTL_SECONDS = 2 * 24 * 60 * 60;
/**
 * The most model calls in one UTC day. Each call costs one KV write for the counter, and each
 * answer that is stored costs one more. A cache hit, a refused request and the health check
 * cost none. With the default cap of 150 that is at most 300 of the 1,000 free writes a day.
 */
export const DEFAULT_MAX_BRIEFINGS_PER_DAY = 150;
