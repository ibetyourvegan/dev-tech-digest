/** Reads the Worker's settings (wrangler.toml [vars]) and its one secret. */

export interface Env {
  GITHUB_REPO?: string;
  WORKFLOW_FILE?: string;
  GIT_REF?: string;
  MAX_AGE_MINUTES?: string | number;
  /** Secret. Fine-grained token for the one repository, with Actions read and write. */
  GITHUB_TOKEN?: string;
}

export interface Settings {
  repo: string; // "owner/name"
  workflowFile: string;
  gitRef: string;
  maxAgeMinutes: number;
  token: string;
}

export const DEFAULT_MAX_AGE_MINUTES = 58;

// Both values become part of a URL on api.github.com, so only the characters GitHub itself
// allows in an owner, a repository and a file name are accepted.
const REPO = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;
const WORKFLOW_FILE = /^[A-Za-z0-9_.-]+\.ya?ml$/;

/** The settings, or the names of the ones that are missing or malformed (never their values). */
export function readSettings(env: Env): Settings | { missing: string[] } {
  const repo = (env.GITHUB_REPO ?? "").trim();
  const workflowFile = (env.WORKFLOW_FILE ?? "").trim();
  const gitRef = (env.GIT_REF ?? "").trim();
  const token = (env.GITHUB_TOKEN ?? "").trim();

  const missing: string[] = [];
  if (!REPO.test(repo)) missing.push("GITHUB_REPO");
  if (!WORKFLOW_FILE.test(workflowFile)) missing.push("WORKFLOW_FILE");
  if (!gitRef) missing.push("GIT_REF");
  if (!token) missing.push("GITHUB_TOKEN");
  if (missing.length > 0) return { missing };

  return { repo, workflowFile, gitRef, token, maxAgeMinutes: readMaxAge(env.MAX_AGE_MINUTES) };
}

/** An unset or unreadable value falls back to the default instead of stopping the clock. */
function readMaxAge(value: string | number | undefined): number {
  const minutes = Number(value);
  return Number.isFinite(minutes) && minutes >= 1 ? Math.floor(minutes) : DEFAULT_MAX_AGE_MINUTES;
}
