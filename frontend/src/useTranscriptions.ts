import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import { BASE_POLL_MS, nextPollDelay } from "./polling";
import type { Transcription } from "./types";

const isActive = (t: Transcription) => t.status === "queued" || t.status === "processing";
const signatureOf = (items: Transcription[]) => items.map((t) => `${t.id}:${t.status}:${t.progress}`).join("|");

/**
 * Loads the transcription list and keeps it fresh.
 *
 * Polling only runs while at least one job is queued/processing, backs off while nothing changes
 * (see ``nextPollDelay``) and pauses while the tab is hidden, so an idle page makes no requests.
 * The server is the source of truth, so a page reload picks up exactly where things were.
 */
export function useTranscriptions() {
  const [items, setItems] = useState<Transcription[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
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
      setItems(fresh);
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

  const hasActive = items.some(isActive);
  useEffect(() => {
    if (!hasActive) return;
    let timer: ReturnType<typeof setTimeout>;
    let cancelled = false;

    const tick = async () => {
      if (!document.hidden) await refresh();
      if (!cancelled) timer = setTimeout(tick, delayRef.current);
    };
    timer = setTimeout(tick, delayRef.current);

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
  }, [hasActive, refresh]);

  return { items, loading, error, refresh };
}
