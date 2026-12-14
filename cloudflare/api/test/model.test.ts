import { describe, expect, it } from "vitest";
import { askModel, classify, type Message, ModelError } from "../src/model";
import { FakeAi, MODEL } from "./fakes";

const MESSAGES: Message[] = [
  { role: "system", content: "rules" },
  { role: "user", content: "reader and videos" },
];
const SCHEMA = { type: "object", properties: { headline: { type: "string" } } };

describe("askModel", () => {
  it("sends the schema the OpenAI way and switches reasoning off", async () => {
    const ai = new FakeAi({ choices: [] });

    await askModel(ai, MODEL, "openai", MESSAGES, SCHEMA, 1_000);

    const { model, input } = ai.calls[0]!;
    expect(model).toBe(MODEL);
    expect(input.messages).toEqual(MESSAGES);
    expect(input.max_tokens).toBe(400);
    expect(input.response_format).toEqual({
      type: "json_schema",
      json_schema: { name: "briefing", strict: true, schema: SCHEMA },
    });
    expect(input.chat_template_kwargs).toEqual({ enable_thinking: false });
  });

  it("sends the schema the original Workers AI way for older models", async () => {
    const ai = new FakeAi({ response: "{}" });

    await askModel(ai, MODEL, "workers-ai", MESSAGES, SCHEMA, 1_000);

    expect(ai.calls[0]?.input.response_format).toEqual({ type: "json_schema", json_schema: SCHEMA });
    expect(ai.calls[0]?.input).not.toHaveProperty("chat_template_kwargs");
  });

  it("asks for plain JSON when no schema is given", async () => {
    const ai = new FakeAi({ response: "{}" });
    await askModel(ai, MODEL, "openai", MESSAGES, null, 1_000);
    expect(ai.calls[0]?.input.response_format).toEqual({ type: "json_object" });
  });

  it("stops waiting after the time limit", async () => {
    const ai = new FakeAi(() => new Promise(() => {})); // a model that never answers

    const waiting = askModel(ai, MODEL, "openai", MESSAGES, SCHEMA, 20);

    await expect(waiting).rejects.toBeInstanceOf(ModelError);
    await expect(waiting).rejects.toMatchObject({ kind: "timeout" });
  });

  it("turns every failure into a ModelError with a kind", async () => {
    const ai = new FakeAi(new Error("3036: You have used up your daily free allocation of 10,000 neurons."));
    await expect(askModel(ai, MODEL, "openai", MESSAGES, SCHEMA, 1_000)).rejects.toMatchObject({ kind: "quota" });
  });
});

describe("classify", () => {
  it.each([
    ["3036: You have used up your daily free allocation of 10,000 neurons. Please upgrade.", "quota"],
    ["InferenceUpstreamError: you have used up your daily free allocation", "quota"],
    ["3040: Capacity temporarily exceeded, please try again.", "capacity"],
    ["3007: Request timeout", "timeout"],
    ["3008: Request was aborted", "timeout"],
    ["5007: No such model @cf/nope/nope or task", "config"],
    ["3042: The model name is invalid", "config"],
    ["5028: @cf/old/model was deprecated on 2026-11-20", "config"],
    ["5035: This model requires a Workers Paid plan.", "config"],
    ["5018: The account is not allowed to access this model", "config"],
    ["JSON Mode couldn't be met", "rejected"],
    ["5006: Error: Type mismatch of '/response_format/json_schema'", "rejected"],
    ["something nobody planned for", "rejected"],
  ])("%s -> %s", (message, kind) => {
    expect(classify(new Error(message))).toBe(kind);
  });

  it("does not mistake a number inside another number for an error code", () => {
    expect(classify(new Error("bad input at offset 130361"))).toBe("rejected");
  });

  it("reads an abort as a timeout", () => {
    expect(classify(new DOMException("The operation was aborted", "AbortError"))).toBe("timeout");
  });
});
