import { describe, expect, it } from "vitest";
import { createDigestLoader, DigestUnavailable, parseDigest } from "../src/digest";
import { sampleData } from "./fakes";

describe("parseDigest", () => {
  it("keeps only videos with a finished summary, newest first", () => {
    const digest = parseDigest(sampleData());

    expect(digest.asOf).toBe("2026-12-14T12:05:40Z");
    expect(digest.videos).toHaveLength(11); // 14 in the file: 2 pending, 1 failed
    const published = digest.videos.map((video) => video.publishedAt);
    expect(published).toEqual([...published].sort().reverse());
    expect(digest.videos[0]).toMatchObject({ id: "q7Fm2KxLp0A", topic: "AI models" });
  });

  it("keeps a key point without a timestamp, as null", () => {
    const video = parseDigest(sampleData()).videos.find((video) => video.id === "Gh8JkL2mNb6");
    expect(video?.keyPoints.map((point) => point.t)).toEqual([null, null, null]);
  });

  it("skips a damaged video and keeps the rest", () => {
    const data = sampleData();
    data.videos[0]!.summary = { tldr: "", key_points: "none" };
    data.videos.push("not a video" as never, { id: "x", summary_status: "ok" });

    expect(parseDigest(data).videos).toHaveLength(10);
  });

  it("caps text sizes, so a damaged file cannot inflate the prompt", () => {
    const data = sampleData();
    data.videos[0]!.title = "T".repeat(5_000);
    data.videos[0]!.summary.key_points = Array.from({ length: 40 }, () => ({ text: "p".repeat(2_000), t: 1 }));

    const video = parseDigest(data).videos.find((video) => video.id === data.videos[0]!.id);

    expect(video?.title.length).toBeLessThanOrEqual(200);
    expect(video?.keyPoints).toHaveLength(5);
    expect(video?.keyPoints[0]?.text.length).toBeLessThanOrEqual(300);
  });

  it.each([null, [], "videos", { videos: "none" }])("refuses a file that is not the digest: %j", (raw) => {
    expect(() => parseDigest(raw)).toThrow(DigestUnavailable);
  });
});

describe("createDigestLoader", () => {
  function setup(answers: Array<() => Response>) {
    let time = 0;
    let fetches = 0;
    const fetchFn = async () => {
      fetches += 1;
      const answer = answers.shift();
      if (!answer) throw new TypeError("fetch failed");
      return answer();
    };
    const load = createDigestLoader(fetchFn, "https://data.example/videos.json", {
      ttlMs: 60_000,
      staleMs: 3_600_000,
      timeoutMs: 1_000,
      now: () => time,
    });
    return { load, fetches: () => fetches, advance: (ms: number) => (time += ms) };
  }
  const good = () => Response.json(sampleData());

  it("fetches once for requests that follow each other within the time to live", async () => {
    const { load, fetches, advance } = setup([good]);
    const first = await load();
    advance(59_000);
    expect(await load()).toBe(first);
    expect(fetches()).toBe(1);
  });

  it("fetches again after the time to live", async () => {
    const { load, fetches, advance } = setup([good, good]);
    await load();
    advance(61_000);
    await load();
    expect(fetches()).toBe(2);
  });

  it("serves the last good copy when a refresh fails", async () => {
    const { load, advance } = setup([good, () => new Response("oops", { status: 500 })]);
    const first = await load();
    advance(61_000);
    expect(await load()).toBe(first);
  });

  it("gives up when the last good copy is too old", async () => {
    const { load, advance } = setup([good]);
    await load();
    advance(3_700_000);
    await expect(load()).rejects.toThrow(DigestUnavailable);
  });

  it.each([
    ["an HTTP error", () => new Response("not found", { status: 404 })],
    ["a page that is not JSON", () => new Response("<html></html>")],
    ["JSON that is not the digest", () => Response.json({ hello: "world" })],
  ])("reports %s as unavailable", async (_name, answer) => {
    await expect(setup([answer]).load()).rejects.toThrow(DigestUnavailable);
  });
});
