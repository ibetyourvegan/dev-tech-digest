import { describe, expect, it } from "vitest";
import { clip, length, safeForLog, tidy } from "../src/text";

describe("text helpers", () => {
  it("tidy trims and joins lines into one", () => {
    expect(tidy("  two\n  lines\t here ")).toBe("two lines here");
    expect(tidy(42)).toBe("");
  });

  it("length counts characters, not UTF-16 units", () => {
    expect(length("🦀🦀")).toBe(2);
  });

  it("clip marks the cut and stays inside the limit", () => {
    expect(clip("short", 10)).toBe("short");
    expect(clip("one two three four five", 12)).toBe("one two ...");
    expect(length(clip("x".repeat(500), 200))).toBe(200);
  });
});

describe("safeForLog", () => {
  const profile = "Backend developer moving into AI agents. I use Python and Claude Code.";

  it("passes an ordinary error text, shortened", () => {
    expect(safeForLog("5006: Type mismatch of '/response_format/type'", profile)).toBe(
      "5006: Type mismatch of '/response_format/type'",
    );
    expect(safeForLog("e".repeat(500), profile)).toHaveLength(160);
  });

  it.each([
    ["the whole profile", `invalid input: ${profile}`],
    ["a piece from the middle", "invalid input: ...moving into AI agents. I use Py..."],
    ["a copy with other spacing, case and punctuation", 'invalid input: "BACKEND  DEVELOPER, MOVING-INTO AI"'],
  ])("withholds a text that repeats %s", (_name, message) => {
    expect(safeForLog(message, profile)).toBe("[withheld: the text repeats the request]");
  });

  it("works for very short profiles and for profiles without letters", () => {
    expect(safeForLog("the reader wrote: Rust", "Rust")).toContain("withheld");
    expect(safeForLog("the reader wrote: ???", "???")).toContain("withheld");
    expect(safeForLog("5007: No such model", "???")).toBe("5007: No such model");
  });
});
