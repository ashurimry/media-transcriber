import { describe, expect, it } from "vitest";
import { applyEvent, mergeSnapshot } from "./events";
import type { Transcription } from "./types";

function row(id: string, overrides: Partial<Transcription> = {}): Transcription {
  return {
    id,
    original_filename: `${id}.mp3`,
    size_bytes: 1,
    status: "queued",
    error_message: null,
    progress: null,
    requested_language: "en",
    language: null,
    duration_seconds: null,
    created_at: "2026-01-01T10:00:00Z",
    updated_at: "2026-01-01T10:00:00Z",
    completed_at: null,
    ...overrides,
  };
}

describe("applyEvent", () => {
  it("replaces a row with a newer version", () => {
    const items = [row("a")];
    const next = applyEvent(items, {
      type: "updated",
      data: row("a", { status: "processing", progress: 40, updated_at: "2026-01-01T10:00:05Z" }),
    });
    expect(next[0].status).toBe("processing");
    expect(next[0].progress).toBe(40);
  });

  it("ignores an event older than the row we already have", () => {
    // The API's 'queued' event can arrive after the worker's 'processing' one.
    const items = [row("a", { status: "processing", updated_at: "2026-01-01T10:00:05Z" })];
    const next = applyEvent(items, {
      type: "updated",
      data: row("a", { status: "queued", updated_at: "2026-01-01T10:00:01Z" }),
    });
    expect(next).toBe(items);
  });

  it("inserts rows we have not seen, newest first", () => {
    const items = [row("old", { created_at: "2026-01-01T09:00:00Z" })];
    const next = applyEvent(items, {
      type: "updated",
      data: row("new", { created_at: "2026-01-01T11:00:00Z" }),
    });
    expect(next.map((t) => t.id)).toEqual(["new", "old"]);
  });

  it("removes deleted rows, and is a no-op for unknown ids", () => {
    const items = [row("a"), row("b")];
    expect(applyEvent(items, { type: "deleted", data: { id: "a" } }).map((t) => t.id)).toEqual([
      "b",
    ]);
    expect(applyEvent(items, { type: "deleted", data: { id: "zzz" } })).toBe(items);
  });
});

describe("mergeSnapshot", () => {
  it("keeps a row we hold in a newer state than the fetched copy", () => {
    const current = [row("a", { status: "completed", updated_at: "2026-01-01T10:00:09Z" })];
    const fetched = [row("a", { status: "processing", updated_at: "2026-01-01T10:00:05Z" })];
    expect(mergeSnapshot(current, fetched)[0].status).toBe("completed");
  });

  it("takes the fetched copy when it is newer", () => {
    const current = [row("a", { updated_at: "2026-01-01T10:00:01Z" })];
    const fetched = [row("a", { status: "failed", updated_at: "2026-01-01T10:00:05Z" })];
    expect(mergeSnapshot(current, fetched)[0].status).toBe("failed");
  });

  it("drops rows the server no longer has (deleted while we were disconnected)", () => {
    const current = [row("gone"), row("kept")];
    expect(mergeSnapshot(current, [row("kept")]).map((t) => t.id)).toEqual(["kept"]);
  });

  it("adds rows we did not know about", () => {
    expect(mergeSnapshot([], [row("new")]).map((t) => t.id)).toEqual(["new"]);
  });
});
