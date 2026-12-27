import { describe, expect, it } from "vitest";
import { BASE_POLL_MS, MAX_POLL_MS, nextPollDelay } from "./polling";

describe("nextPollDelay", () => {
  it("backs off while nothing changes, up to the maximum", () => {
    const delays: number[] = [];
    let delay = BASE_POLL_MS;
    for (let i = 0; i < 8; i++) {
      delay = nextPollDelay(delay, false);
      delays.push(delay);
    }
    expect(delays.slice(0, 4)).toEqual([7500, 11250, 16875, 25313]);
    expect(delays.at(-1)).toBe(MAX_POLL_MS);
    expect(Math.max(...delays)).toBe(MAX_POLL_MS);
  });

  it("resets to the base interval when something changed", () => {
    expect(nextPollDelay(MAX_POLL_MS, true)).toBe(BASE_POLL_MS);
  });
});
