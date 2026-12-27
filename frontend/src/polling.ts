export const BASE_POLL_MS = 5000;
export const MAX_POLL_MS = 30000;
const BACKOFF_FACTOR = 1.5;

/**
 * Adaptive polling: start fast, slow down while nothing changes (5s, 8s, 12s, 18s, 27s, 30s...)
 * and snap back to the base interval as soon as something does change. A failed request counts
 * as "nothing changed", so an unreachable server is not hammered either.
 */
export function nextPollDelay(currentMs: number, changed: boolean): number {
  if (changed) return BASE_POLL_MS;
  return Math.min(Math.round(currentMs * BACKOFF_FACTOR), MAX_POLL_MS);
}
