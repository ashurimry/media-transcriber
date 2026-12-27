import type { Transcription } from "./types";

/** A live update pushed by the server over SSE. */
export type LiveEvent =
  | { type: "updated"; data: Transcription }
  | { type: "deleted"; data: { id: string } };

const time = (t: Transcription) => Date.parse(t.updated_at);

/** Server-side `updated_at` decides which copy of a row is newer; ties favour the incoming one. */
const isAtLeastAsNew = (incoming: Transcription, existing: Transcription) =>
  time(incoming) >= time(existing);

export function sortNewestFirst(items: Transcription[]): Transcription[] {
  return [...items].sort(
    (a, b) => Date.parse(b.created_at) - Date.parse(a.created_at) || a.id.localeCompare(b.id),
  );
}

/**
 * Applies one live event to the list.
 *
 * Events can arrive out of order relative to a list fetch (for example the API's "queued" event
 * can land after the worker's "processing" one), so an `updated` event never overwrites a row
 * that is already newer.
 */
export function applyEvent(items: Transcription[], event: LiveEvent): Transcription[] {
  if (event.type === "deleted") {
    return items.some((t) => t.id === event.data.id)
      ? items.filter((t) => t.id !== event.data.id)
      : items;
  }

  const incoming = event.data;
  const index = items.findIndex((t) => t.id === incoming.id);
  if (index === -1) return sortNewestFirst([...items, incoming]);
  if (!isAtLeastAsNew(incoming, items[index])) return items;
  return items.map((t, i) => (i === index ? incoming : t));
}

/**
 * Combines a freshly fetched list with what we already show (some of which may have arrived
 * live while the request was in flight). The fetched list decides *which* rows exist (so rows
 * deleted while we were disconnected disappear), but a row we already hold in a newer state
 * wins over the fetched copy.
 */
export function mergeSnapshot(current: Transcription[], fetched: Transcription[]): Transcription[] {
  const byId = new Map(current.map((t) => [t.id, t]));
  return fetched.map((item) => {
    const existing = byId.get(item.id);
    return existing && !isAtLeastAsNew(item, existing) ? existing : item;
  });
}
