// GET /api/health. All behaviour lives in src/health.ts.

import { handleHealth } from "../../src/health";
import { serviceFor } from "../../src/instance";
import type { Env } from "../../src/service";

export const onRequest: PagesFunction<Env> = (context) => handleHealth(context.request, serviceFor(context.env));
