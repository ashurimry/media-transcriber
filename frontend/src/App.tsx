import { useState } from "react";
import { ConfirmDeleteDialog } from "./components/ConfirmDeleteDialog";
import { TranscriptModal } from "./components/TranscriptModal";
import { TranscriptionsTable } from "./components/TranscriptionsTable";
import { UploadDialog } from "./components/UploadDialog";
import type { Transcription } from "./types";
import { useTranscriptions } from "./useTranscriptions";

export function App() {
  const { items, loading, error, refresh } = useTranscriptions();
  const [uploadOpen, setUploadOpen] = useState(false);
  const [viewing, setViewing] = useState<Transcription | null>(null);
  const [deleting, setDeleting] = useState<Transcription | null>(null);

  return (
    <main className="container">
      <header className="page-header">
        <div>
          <h1>Media Transcriber</h1>
          <p className="muted">Upload audio or video and get a transcript back.</p>
        </div>
        <button className="button button-primary" onClick={() => setUploadOpen(true)}>
          Upload new file
        </button>
      </header>

      {error && (
        <p className="banner error" role="alert">
          {error} {items.length > 0 && "Showing the last known data."}
        </p>
      )}

      {loading ? (
        <p className="muted">Loading…</p>
      ) : items.length === 0 && !error ? (
        <div className="empty">
          <p>No transcriptions yet.</p>
          <button className="button button-primary" onClick={() => setUploadOpen(true)}>
            Upload your first file
          </button>
        </div>
      ) : (
        <TranscriptionsTable items={items} onView={setViewing} onDelete={setDeleting} />
      )}

      {uploadOpen && (
        <UploadDialog onClose={() => setUploadOpen(false)} onUploaded={() => void refresh()} />
      )}
      {viewing && <TranscriptModal transcription={viewing} onClose={() => setViewing(null)} />}
      {deleting && (
        <ConfirmDeleteDialog
          transcription={deleting}
          onClose={() => setDeleting(null)}
          onDeleted={() => void refresh()}
        />
      )}
    </main>
  );
}
