// POST /api/briefing (and its OPTIONS preflight). All behaviour lives in src/briefing.ts.

import { handleBriefing } from "../../src/briefing";
import { serviceFor } from "../../src/instance";
import type { Env } from "../../src/service";

export const onRequest: PagesFunction<Env> = (context) =>
  handleBriefing(context.request, serviceFor(context.env), (promise) => context.waitUntil(promise));
