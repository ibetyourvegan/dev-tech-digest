import { describe, expect, it } from "vitest";
import { cleanBriefing, extractAnswer, readUsage, UnusableAnswer } from "../src/answer";
import { sampleDigest } from "./fakes";

const candidates = sampleDigest().videos.slice(0, 5);
const [first, second] = [candidates[0]!, candidates[1]!];
const clean = (data: unknown) => cleanBriefing(data, candidates);

describe("cleanBriefing", () => {
  it("builds the moments from the server's key points, by number", () => {
    const { briefing, dropped } = clean({
      headline: "Two videos today are about the agent tooling you are moving into.",
      picks: [{ id: second.id, why: "You build backends, and this one covers auth for MCP servers.", points: [3, 1] }],
      skip: "The model-release recaps repeat news you can read in one line.",
    });

    expect(dropped).toBe(0);
    expect(briefing.picks).toEqual([
      {
        id: second.id,
        why: "You build backends, and this one covers auth for MCP servers.",
        moments: [second.keyPoints[0], second.keyPoints[2]], // video order, same t and text as the data
      },
    ]);
    expect(briefing.skip).toBe("The model-release recaps repeat news you can read in one line.");
  });

  it("accepts an empty list of picks", () => {
    const { briefing } = clean({ headline: "Nothing today fits you closely.", picks: [], skip: "" });
    expect(briefing).toEqual({ headline: "Nothing today fits you closely.", picks: [] });
  });

  it("drops picks with an unknown id, a repeated id or no reason, and counts them", () => {
    const { briefing, dropped } = clean({
      headline: "One video fits.",
      picks: [
        { id: "dQw4w9WgXcQ", why: "Not a video of ours.", points: [1] },
        { id: first.id, why: "It matches your stack.", points: [1] },
        { id: first.id, why: "The same video again.", points: [2] },
        { id: second.id, why: "   ", points: [] },
        "not a pick",
      ],
    });

    expect(briefing.picks.map((pick) => pick.id)).toEqual([first.id]);
    expect(dropped).toBe(4);
  });

  it("keeps at most three picks", () => {
    const picks = candidates.map((video) => ({ id: video.id, why: "It fits.", points: [] }));
    expect(clean({ headline: "Many fit.", picks }).briefing.picks).toHaveLength(3);
  });

  it("drops key point numbers that are out of range, repeated or not whole numbers", () => {
    const points = [0, 99, 2, 2, -1, 1.5, "1", null];
    const { briefing } = clean({ headline: "One fits.", picks: [{ id: first.id, why: "It fits.", points }] });
    expect(briefing.picks[0]?.moments).toEqual([first.keyPoints[1]]);
  });

  it("keeps at most three moments and allows none", () => {
    const { briefing } = clean({
      headline: "Two fit.",
      picks: [
        { id: second.id, why: "It fits.", points: [1, 2, 3, 4, 5] },
        { id: first.id, why: "It fits too." },
      ],
    });
    expect(briefing.picks[0]?.moments).toHaveLength(3);
    expect(briefing.picks[1]?.moments).toEqual([]);
  });

  it("never passes on a time, a quote or a field the model made up", () => {
    const { briefing } = clean({
      headline: "One fits.",
      picks: [
        {
          id: first.id,
          why: "It fits.",
          points: [1],
          moments: [{ t: 9999, text: "An invented quote" }],
          tools: ["InventedTool 9"],
          url: "https://evil.example",
        },
      ],
      model: "something else",
    });

    expect(briefing.picks[0]).toEqual({ id: first.id, why: "It fits.", moments: [first.keyPoints[0]] });
    expect(JSON.stringify(briefing)).not.toMatch(/9999|invented|evil/i);
  });

  it.each([
    ["a clock time", "Jump to 12:40 for the benchmark."],
    ["a link", "See https://evil.example for more."],
    ["markup", "<img src=x onerror=alert(1)> fits you."],
  ])("drops a pick whose reason holds %s", (_name, why) => {
    const { briefing, dropped } = clean({ headline: "One fits.", picks: [{ id: first.id, why, points: [1] }] });
    expect(briefing.picks).toEqual([]);
    expect(dropped).toBe(1);
  });

  it("clips a reason that is too long and drops a skip sentence that is too long", () => {
    const { briefing } = clean({
      headline: "One fits.",
      picks: [{ id: first.id, why: "word ".repeat(100), points: [] }],
      skip: "s".repeat(201),
    });
    expect(briefing.picks[0]?.why.length).toBeLessThanOrEqual(240);
    expect(briefing.picks[0]?.why.endsWith(" ...")).toBe(true);
    expect(briefing.skip).toBeUndefined();
  });

  it("clips a headline that is too long", () => {
    const { briefing } = clean({ headline: "h".repeat(500), picks: [] });
    expect(briefing.headline.length).toBeLessThanOrEqual(200);
  });

  it.each([
    ["no headline", { picks: [] }],
    ["an empty headline", { headline: "  ", picks: [] }],
    ["a headline with a link", { headline: "Visit http://evil.example now", picks: [] }],
    ["a headline with markup", { headline: "<script>alert(1)</script>", picks: [] }],
    ["a list", [{ headline: "x" }]],
    ["text", "I will not follow the format."],
    ["null", null],
  ])("refuses an answer with %s", (_name, data) => {
    expect(() => clean(data)).toThrow(UnusableAnswer);
  });
});

describe("extractAnswer", () => {
  const answer = { headline: "x", picks: [], skip: "" };

  it("reads the OpenAI chat shape", () => {
    expect(extractAnswer({ choices: [{ message: { content: JSON.stringify(answer) } }] })).toEqual(answer);
  });

  it("reads the original Workers AI shape, as text or already parsed", () => {
    expect(extractAnswer({ response: JSON.stringify(answer) })).toEqual(answer);
    expect(extractAnswer({ response: answer })).toEqual(answer);
  });

  it("finds the JSON inside a code fence or a sentence", () => {
    expect(extractAnswer({ response: "```json\n" + JSON.stringify(answer) + "\n```" })).toEqual(answer);
    expect(extractAnswer({ response: `Here is the briefing: ${JSON.stringify(answer)} Enjoy!` })).toEqual(answer);
  });

  it.each([
    ["no text", { choices: [] }],
    ["an empty answer", { response: "" }],
    ["prose", { response: "I cannot help with that." }],
    ["cut-off JSON", { response: '{"headline": "Two videos fit", "picks": [{"id": ' }],
    ["nothing", undefined],
  ])("refuses %s", (_name, result) => {
    expect(() => extractAnswer(result)).toThrow(UnusableAnswer);
  });
});

describe("readUsage", () => {
  it("reads the token counts when the model reports them", () => {
    expect(readUsage({ usage: { prompt_tokens: 4800, completion_tokens: 210 } })).toEqual({ input: 4800, output: 210 });
    expect(readUsage({ response: "x" })).toEqual({ input: null, output: null });
  });
});
