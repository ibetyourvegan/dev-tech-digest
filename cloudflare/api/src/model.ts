/**
 * The one call to Workers AI, and what each of its failures means.
 *
 * Like the Gemini client of the pipeline, every failure gets a kind, and the caller plans one
 * reaction per kind (see briefing.ts). The model id is a setting, so nothing here is tied to
 * one model: both request styles and both result shapes of Workers AI are handled.
 */

import { MAX_OUTPUT_TOKENS } from "./limits";

/** The part of the Workers AI binding this service uses. Tests pass a fake. */
export interface AiBinding {
  run(model: string, input: Record<string, unknown>, options?: { signal?: AbortSignal }): Promise<unknown>;
}

/**
 * How the response schema is sent. Workers AI has two generations of text models:
 * - "openai": models with the OpenAI chat interface (Gemma 4, GLM, gpt-oss, ...).
 * - "workers-ai": the original interface (Llama 3.x, Mistral Small 3.1, Granite, ...).
 */
export type SchemaStyle = "openai" | "workers-ai";

export type ModelFailure =
  | "quota" // the free daily allowance of the account is spent
  | "capacity" // the model has no free capacity right now
  | "timeout" // no answer within our time limit
  | "config" // wrong model id, a model that needs a paid plan, a deprecated model
  | "rejected"; // the request itself was refused, for example a schema the model cannot follow

export class ModelError extends Error {
  constructor(
    readonly kind: ModelFailure,
    message: string,
  ) {
    super(message);
  }
}

export interface Message {
  role: "system" | "user";
  content: string;
}

/**
 * Ask the model once. `schema` null means "plain JSON mode": the prompt alone describes the shape.
 * Returns the raw result. Throws ModelError, never anything else.
 */
export async function askModel(
  ai: AiBinding,
  model: string,
  style: SchemaStyle,
  messages: Message[],
  schema: object | null,
  timeoutMs: number,
): Promise<unknown> {
  const input: Record<string, unknown> = {
    messages,
    max_tokens: MAX_OUTPUT_TOKENS,
    temperature: 0.2, // a briefing should be steady, not creative
    response_format: responseFormat(style, schema),
  };
  if (style === "openai") {
    // Reasoning models think before they answer and bill those tokens as output. Picking three
    // videos from a list does not need it, and the neuron budget is counted without it.
    input.chat_template_kwargs = { enable_thinking: false };
  }

  const signal = AbortSignal.timeout(timeoutMs);
  try {
    // The binding takes the signal, and the race makes sure we stop waiting even if it does not.
    return await Promise.race([ai.run(model, input, { signal }), rejectOnAbort(signal)]);
  } catch (error) {
    throw new ModelError(classify(error), describe(error));
  }
}

function responseFormat(style: SchemaStyle, schema: object | null): object {
  if (schema === null) return { type: "json_object" };
  return style === "openai"
    ? { type: "json_schema", json_schema: { name: "briefing", strict: true, schema } }
    : { type: "json_schema", json_schema: schema };
}

function rejectOnAbort(signal: AbortSignal): Promise<never> {
  return new Promise((_, reject) => {
    signal.addEventListener("abort", () => reject(new DOMException("no answer in time", "TimeoutError")), {
      once: true,
    });
  });
}

/**
 * Workers AI reports failures as errors whose text starts with an internal code
 * (https://developers.cloudflare.com/workers-ai/platform/errors/). The code and a phrase of the
 * documented message are both checked, because the text is all the binding gives us.
 */
export function classify(error: unknown): ModelFailure {
  if (error instanceof Error && (error.name === "TimeoutError" || error.name === "AbortError")) return "timeout";
  const text = describe(error).toLowerCase();
  const says = (...phrases: string[]) => phrases.some((phrase) => text.includes(phrase));
  const code = (...codes: number[]) => codes.some((number) => new RegExp(`\\b${number}\\b`).test(text));

  if (code(3036) || says("daily free allocation")) return "quota";
  if (code(3040) || says("capacity temporarily exceeded")) return "capacity";
  if (code(3007, 3008) || says("timeout", "timed out", "aborted")) return "timeout";
  // No such model, invalid model id, deprecated, needs a paid plan, not allowed for this account.
  if (code(5007, 3042, 5028, 5035, 5018, 3041, 5016, 3023) || says("no such model", "deprecated", "paid plan")) {
    return "config";
  }
  return "rejected";
}

function describe(error: unknown): string {
  return error instanceof Error ? `${error.name}: ${error.message}` : String(error);
}
