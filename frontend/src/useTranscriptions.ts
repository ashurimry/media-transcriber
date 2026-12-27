import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import { applyEvent, mergeSnapshot } from "./events";
import { BASE_POLL_MS, MAX_POLL_MS, nextPollDelay } from "./polling";
import type { Transcription } from "./types";

const isActive = (t: Transcription) => t.status === "queued" || t.status === "processing";
const signatureOf = (items: Transcription[]) =>
  items.map((t) => `${t.id}:${t.status}:${t.progress}`).join("|");

const STREAM_RETRY_START_MS = 3000;
const STREAM_RETRY_MAX_MS = 30000;

/**
 * Loads the transcription list and keeps it fresh.
 *
 * Primary channel: a Server-Sent Events stream pushes every row change, so progress is smooth.
 * Safety net: polling. While the stream is down it polls (adaptive: 5 s backing off to 30 s,
 * paused in a hidden tab). While the stream is up it still polls at the slowest rate, so a stream
 * that silently stalls (for example behind a buffering proxy) cannot leave the page stale.
 *
 * Events are only hints, and Redis does not replay them, so every (re)connect re-fetches the
 * full list. The server is the source of truth: a page reload picks up exactly where things were.
 */
export function useTranscriptions() {
  const [items, setItems] = useState<Transcription[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [live, setLive] = useState(false);
  // Guards against an older, slower response overwriting a newer one.
  const latestRequest = useRef(0);
  const delayRef = useRef(BASE_POLL_MS);
  const signatureRef = useRef<string | null>(null);

  const refresh = useCallback(async () => {
    const requestId = ++latestRequest.current;
    try {
      const { items: fresh } = await api.list();
      if (requestId !== latestRequest.current) return;
      const signature = signatureOf(fresh);
      delayRef.current = nextPollDelay(delayRef.current, signature !== signatureRef.current);
      signatureRef.current = signature;
      // Merge, don't replace: live events may have delivered newer rows while we were fetching.
      setItems((current) => mergeSnapshot(current, fresh));
      setError(null);
    } catch (err) {
      if (requestId !== latestRequest.current) return;
      delayRef.current = nextPollDelay(delayRef.current, false);
      setError(err instanceof ApiError ? err.message : "Could not load transcriptions.");
    } finally {
      if (requestId === latestRequest.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  // --- live stream -------------------------------------------------------------------------
  useEffect(() => {
    if (typeof EventSource === "undefined") return; // very old browser: polling only

    let source: EventSource | null = null;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    let retryMs = STREAM_RETRY_START_MS;
    let stopped = false;

    const connect = () => {
      const stream = new EventSource(api.eventsUrl);
      source = stream;

      stream.onopen = () => {
        retryMs = STREAM_RETRY_START_MS;
        setLive(true);
        void refresh(); // catch up on anything published while we were not listening
      };
      stream.onerror = () => {
        setLive(false);
        // Network drops: the browser reconnects by itself. But after an HTTP error (for example
        // 503 while Redis is down) it gives up for good (readyState CLOSED), so retry manually.
        if (stream.readyState === EventSource.CLOSED && !stopped) {
          stream.close();
          retryTimer = setTimeout(connect, retryMs);
          retryMs = Math.min(retryMs * 2, STREAM_RETRY_MAX_MS);
        }
      };
      stream.addEventListener("updated", (event) => {
        const data = JSON.parse((event as MessageEvent<string>).data) as Transcription;
        setItems((current) => applyEvent(current, { type: "updated", data }));
      });
      stream.addEventListener("deleted", (event) => {
        const data = JSON.parse((event as MessageEvent<string>).data) as { id: string };
        setItems((current) => applyEvent(current, { type: "deleted", data }));
      });
    };

    connect();
    return () => {
      stopped = true;
      clearTimeout(retryTimer);
      source?.close();
      setLive(false);
    };
  }, [refresh]);

  // --- polling (fallback / safety net) -----------------------------------------------------
  const hasActive = items.some(isActive);
  useEffect(() => {
    if (!hasActive) return;
    let timer: ReturnType<typeof setTimeout>;
    let cancelled = false;
    const nextDelay = () => (live ? MAX_POLL_MS : delayRef.current);

    const tick = async () => {
      if (!document.hidden) await refresh();
      if (!cancelled) timer = setTimeout(tick, nextDelay());
    };
    timer = setTimeout(tick, nextDelay());

    // Coming back to the tab: show fresh data right away and restart from the fast interval.
    const onVisible = () => {
      if (document.hidden) return;
      delayRef.current = BASE_POLL_MS;
      clearTimeout(timer);
      void tick();
    };
    document.addEventListener("visibilitychange", onVisible);

    return () => {
      cancelled = true;
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [hasActive, live, refresh]);

  return { items, loading, error, refresh };
}
