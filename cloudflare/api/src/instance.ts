/**
 * One Service per Worker instance, built on the first request and reused after that.
 * This is what lets the parsed data file and the day's highest count survive between requests.
 */

import { createService, type Env, type Service } from "./service";

let service: Service | null = null;

export function serviceFor(env: Env): Service {
  service ??= createService(env, (input, init) => fetch(input, init));
  return service;
}
