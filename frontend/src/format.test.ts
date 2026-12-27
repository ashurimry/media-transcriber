import { describe, expect, it } from "vitest";
import { formatBytes, formatDuration, formatLanguage } from "./format";

describe("formatBytes", () => {
  it.each([
    [0, "0 B"],
    [1023, "1023 B"],
    [1024, "1.0 KB"],
    [1536, "1.5 KB"],
    [5 * 1024 * 1024, "5.0 MB"],
    [250 * 1024 * 1024, "250 MB"],
    [3 * 1024 ** 3, "3.0 GB"],
  ])("%d -> %s", (input, expected) => {
    expect(formatBytes(input)).toBe(expected);
  });
});

describe("formatDuration", () => {
  it.each([
    [null, "—"],
    [5, "0:05"],
    [65, "1:05"],
    [3725, "1:02:05"],
  ])("%s -> %s", (input, expected) => {
    expect(formatDuration(input)).toBe(expected);
  });
});

describe("formatLanguage", () => {
  it("prefers the detected language over the requested one", () => {
    expect(formatLanguage("es", "auto")).toBe("ES");
  });
  it("falls back to the requested language, and labels auto", () => {
    expect(formatLanguage(null, "fr")).toBe("FR");
    expect(formatLanguage(null, "auto")).toBe("Auto");
  });
});
