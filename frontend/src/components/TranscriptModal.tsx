import { useEffect, useState } from "react";
import { api, ApiError } from "../api";
import type { Transcription, TranscriptionDetail } from "../types";
import { Modal } from "./Modal";

export function TranscriptModal({
  transcription,
  onClose,
}: {
  transcription: Transcription;
  onClose: () => void;
}) {
  const [detail, setDetail] = useState<TranscriptionDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    api
      .get(transcription.id)
      .then(setDetail)
      .catch((err) => setError(err instanceof ApiError ? err.message : "Could not load transcript."));
  }, [transcription.id]);

  const copy = async () => {
    if (!detail?.text) return;
    await navigator.clipboard.writeText(detail.text);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };

  return (
    <Modal title={transcription.original_filename} onClose={onClose}>
      {error && <p className="error">{error}</p>}
      {!detail && !error && <p className="muted">Loading…</p>}
      {detail && (
        <>
          <p className="transcript">
            {detail.text || <span className="muted">No speech was detected in this file.</span>}
          </p>
          <footer className="modal-footer">
            <button className="button" onClick={copy} disabled={!detail.text}>
              {copied ? "Copied!" : "Copy text"}
            </button>
          </footer>
        </>
      )}
    </Modal>
  );
}
