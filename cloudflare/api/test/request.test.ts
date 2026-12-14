import { describe, expect, it } from "vitest";
import { BadRequest, parseBriefingRequest } from "../src/request";

const parse = (body: unknown) => parseBriefingRequest(JSON.stringify(body));

describe("parseBriefingRequest", () => {
  it("accepts the request of the contract", () => {
    expect(
      parse({
        profile: "Backend developer moving into AI agents.",
        interests: ["MCP", "AI coding tools", "Claude Code"],
        saved: ["Cnm1S_POLoI"],
      }),
    ).toEqual({
      profile: "Backend developer moving into AI agents.",
      interests: ["MCP", "AI coding tools", "Claude Code"],
      saved: ["Cnm1S_POLoI"],
    });
  });

  it("needs only a profile", () => {
    expect(parse({ profile: "  Rust and WebAssembly.  " })).toEqual({
      profile: "Rust and WebAssembly.",
      interests: [],
      saved: [],
    });
    expect(parse({ profile: "x", interests: null, saved: null })).toMatchObject({ interests: [], saved: [] });
  });

  it.each([
    ["no profile", {}],
    ["an empty profile", { profile: "   " }],
    ["a profile that is not text", { profile: ["I am a list"] }],
    ["a profile of 401 characters", { profile: "a".repeat(401) }],
    ["13 interests", { profile: "x", interests: Array.from({ length: 13 }, (_, i) => `topic ${i}`) }],
    ["an interest of 41 characters", { profile: "x", interests: ["b".repeat(41)] }],
    ["an interest that is not text", { profile: "x", interests: [{ topic: "MCP" }] }],
    ["interests that are not a list", { profile: "x", interests: "MCP" }],
    ["21 saved videos", { profile: "x", saved: Array.from({ length: 21 }, (_, i) => `video${i}`) }],
    ["a saved id with other characters", { profile: "x", saved: ["../../etc/passwd"] }],
    ["a saved id that is not text", { profile: "x", saved: [42] }],
    ["a list instead of an object", ["profile"]],
  ])("refuses %s", (_name, body) => {
    expect(() => parse(body)).toThrow(BadRequest);
  });

  it("refuses a body that is not JSON", () => {
    expect(() => parseBriefingRequest("profile=hello")).toThrow(BadRequest);
  });

  it("accepts the limits exactly: 400 characters, 12 interests of 40, 20 saved", () => {
    const request = parse({
      profile: "a".repeat(400),
      interests: Array.from({ length: 12 }, (_, i) => `${i}`.padEnd(40, "c")),
      saved: Array.from({ length: 20 }, (_, i) => `video-${i}`),
    });
    expect(request.interests).toHaveLength(12);
    expect(request.saved).toHaveLength(20);
  });

  it("counts an emoji as one character", () => {
    expect(parse({ profile: "🦀".repeat(400) }).profile).toHaveLength(800); // 400 characters, 800 UTF-16 units
  });

  it("tidies interests: trims, drops empty ones and repeats", () => {
    expect(parse({ profile: "x", interests: [" MCP ", "", "MCP", "agent\n frameworks"] }).interests).toEqual([
      "MCP",
      "agent frameworks",
    ]);
  });

  it("drops repeated saved ids", () => {
    expect(parse({ profile: "x", saved: ["abc", "abc", "def"] }).saved).toEqual(["abc", "def"]);
  });

  it("ignores fields it does not know, so the client cannot send content", () => {
    const request = parse({ profile: "x", videos: [{ id: "fake", title: "Injected" }], model: "other" });
    expect(Object.keys(request).sort()).toEqual(["interests", "profile", "saved"]);
  });
});
