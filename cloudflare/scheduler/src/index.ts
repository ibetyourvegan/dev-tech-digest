/**
 * Scheduler Worker: the dependable clock of Dev Tech Digest.
 *
 * GitHub's own `schedule` trigger can stay silent for hours on a new repository, and the digest
 * has to fetch new videos every hour. So a Cron Trigger wakes this Worker every 10 minutes and it
 * starts the Digest workflow (workflow_dispatch) when a full run is due. See decide.ts for the
 * rule and tick.ts for the two GitHub calls.
 *
 * Only a `scheduled` handler is exported: the Worker has no HTTP address at all.
 */

import type { Env } from "./settings";
import { tick } from "./tick";

export default {
  async scheduled(_controller, env, _ctx): Promise<void> {
    const outcome = await tick(env, (input, init) => fetch(input, init), new Date());
    console.log(JSON.stringify(outcome)); // the one log line of this tick
  },
} satisfies ExportedHandler<Env>;
