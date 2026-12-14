/**
 * The request body of POST /api/briefing, checked before anything else runs.
 *
 * Everything here is cheap and happens first: a request that breaks a rule never reaches the
 * data, the cache or the model.
 */

import { MAX_INTEREST_CHARS, MAX_INTERESTS, MAX_PROFILE_CHARS, MAX_SAVED } from "./limits";
import { isRecord, length, tidy } from "./text";

export interface BriefingRequest {
  /** Free text by the visitor, 1 to 400 characters. Untrusted: see prompt.ts. */
  profile: string;
  /** Up to 12 short strings: topic tags, tool names, the visitor's own words. Untrusted too. */
  interests: string[];
  /** Up to 20 ids of videos the visitor bookmarked. Looked up in the server's own data. */
  saved: string[];
}

/** The body broke a rule. `message` is written for the visitor and safe to show as it is. */
export class BadRequest extends Error {}

/** YouTube ids are 11 of these characters. Anything else cannot be one of our videos. */
const VIDEO_ID = /^[A-Za-z0-9_-]{1,32}$/;

export function parseBriefingRequest(bodyText: string): BriefingRequest {
  let body: unknown;
  try {
    body = JSON.parse(bodyText);
  } catch {
    throw new BadRequest("The request is not valid JSON.");
  }
  if (!isRecord(body)) throw new BadRequest("The request must be a JSON object.");

  const profile = typeof body.profile === "string" ? body.profile.trim() : "";
  if (!profile) throw new BadRequest("Tell the briefing a little about yourself first.");
  if (length(profile) > MAX_PROFILE_CHARS) {
    throw new BadRequest(`Keep your profile to ${MAX_PROFILE_CHARS} characters or fewer.`);
  }

  return { profile, interests: readInterests(body.interests), saved: readSaved(body.saved) };
}

function readInterests(value: unknown): string[] {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value) || value.length > MAX_INTERESTS) {
    throw new BadRequest(`Send at most ${MAX_INTERESTS} interests.`);
  }
  const interests: string[] = [];
  for (const item of value) {
    if (typeof item !== "string") throw new BadRequest("Each interest must be a short text.");
    const interest = tidy(item);
    if (length(interest) > MAX_INTEREST_CHARS) {
      throw new BadRequest(`Keep each interest to ${MAX_INTEREST_CHARS} characters or fewer.`);
    }
    if (interest && !interests.includes(interest)) interests.push(interest);
  }
  return interests;
}

function readSaved(value: unknown): string[] {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value) || value.length > MAX_SAVED) {
    throw new BadRequest(`Send at most ${MAX_SAVED} saved videos.`);
  }
  const saved: string[] = [];
  for (const item of value) {
    if (typeof item !== "string" || !VIDEO_ID.test(item)) {
      throw new BadRequest("A saved video id is not valid.");
    }
    if (!saved.includes(item)) saved.push(item);
  }
  return saved;
}
