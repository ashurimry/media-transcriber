import type { TranscriptionStatus } from "../types";

const LABELS: Record<TranscriptionStatus, string> = {
  queued: "Queued",
  processing: "Processing",
  completed: "Completed",
  failed: "Failed",
};

export function StatusBadge({ status }: { status: TranscriptionStatus }) {
  return (
    <span className={`badge badge-${status}`}>
      {status === "processing" && <span className="spinner" aria-hidden="true" />}
      {LABELS[status]}
    </span>
  );
}
