import { describe, expect, it } from "vitest";
import { cacheKey, dataStamp, readAnswer, storeAnswer } from "../src/cache";
import type { BriefingRequest } from "../src/request";
import { FakeKv, MODEL, PROFILE, sampleData, sampleDigest } from "./fakes";
import { parseDigest } from "../src/digest";

const STAMP = dataStamp(sampleDigest().videos.slice(0, 5));
const request = (overrides: Partial<BriefingRequest> = {}): BriefingRequest => ({
  profile: PROFILE,
  interests: ["MCP", "Claude Code"],
  saved: [],
  ...overrides,
});
const keyOf = (asked: BriefingRequest, saved: string[] = [], stamp = STAMP, model = MODEL) =>
  cacheKey(asked, saved, stamp, model);

describe("cacheKey", () => {
  it("is a hash: the reader's words are not in it", async () => {
    const key = await keyOf(request());
    expect(key).toMatch(/^briefing:v2:[0-9a-f]{64}$/);
    expect(key).not.toContain("Backend");
  });

  it("is the same for the same reader, however the text is spaced, cased or ordered", async () => {
    const key = await keyOf(request(), ["b", "a"]);
    const same = await keyOf(
      request({ profile: `  ${PROFILE.toUpperCase().replace(/ /g, "  \n")} `, interests: ["claude  code", "mcp", "MCP"] }),
      ["a", "b"],
    );
    expect(same).toBe(key);
  });

  it("changes with the profile, the interests, the bookmarks, the data and the model", async () => {
    const keys = await Promise.all([
      keyOf(request()),
      keyOf(request({ profile: `${PROFILE} And Rust.` })),
      keyOf(request({ interests: ["MCP"] })),
      keyOf(request(), ["q7Fm2KxLp0A"]),
      keyOf(request(), [], `${STAMP},new@2026-12-14T17:00:00Z`),
      keyOf(request(), [], STAMP, "@cf/other/model"),
    ]);
    expect(new Set(keys).size).toBe(keys.length);
  });
});

describe("dataStamp", () => {
  it("does not change when only view counts are refreshed", () => {
    const data = sampleData();
    const before = dataStamp(parseDigest(data).videos);
    data.updated_at = "2026-12-14T13:05:40Z";
    for (const video of data.videos) video.stats = { views: 999_999, likes: 1, comments: 1, as_of: data.updated_at };

    expect(dataStamp(parseDigest(data).videos)).toBe(before);
  });

  it("changes when a summary is rewritten or a video arrives", () => {
    const data = sampleData();
    const before = dataStamp(parseDigest(data).videos);
    data.videos[0]!.summary.created_at = "2026-12-14T13:05:40Z";
    const rewritten = dataStamp(parseDigest(data).videos);
    data.videos.find((video) => video.summary_status === "pending")!.summary_status = "failed";

    expect(rewritten).not.toBe(before);
    expect(dataStamp(parseDigest(data).videos.slice(1))).not.toBe(rewritten);
  });
});

describe("stored answers", () => {
  const answer = { headline: "One fits.", picks: [], model: MODEL, generated_at: "2026-12-14T16:02:11Z" };

  it("are kept for 24 hours and read back", async () => {
    const kv = new FakeKv();
    await storeAnswer(kv, "briefing:v1:abc", answer);

    expect(kv.ttls.get("briefing:v1:abc")).toBe(86_400);
    expect(await readAnswer(kv, "briefing:v1:abc")).toEqual(answer);
  });

  it("count as a miss when missing or damaged", async () => {
    const kv = new FakeKv();
    kv.entries.set("damaged", "{not json");
    kv.entries.set("other", JSON.stringify({ hello: "world" }));

    expect(await readAnswer(kv, "missing")).toBeNull();
    expect(await readAnswer(kv, "damaged")).toBeNull();
    expect(await readAnswer(kv, "other")).toBeNull();
  });
});
