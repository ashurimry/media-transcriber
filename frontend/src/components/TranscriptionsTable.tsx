import { api } from "../api";
import { formatBytes, formatDate, formatDuration, formatLanguage } from "../format";
import type { Transcription } from "../types";
import { ActionIcon } from "./ActionIcon";
import { CaptionsIcon, DownloadIcon, EyeIcon } from "./icons";
import { StatusBadge } from "./StatusBadge";

interface Props {
  items: Transcription[];
  onView: (item: Transcription) => void;
  onDelete: (item: Transcription) => void;
}

/** Why the transcript actions are unavailable, or undefined when they can be used. */
function unavailableReason(item: Transcription): string | undefined {
  if (item.status === "completed") return undefined;
  return item.status === "failed" ? "Transcription failed" : "Not ready yet";
}

export function TranscriptionsTable({ items, onView, onDelete }: Props) {
  return (
    <table className="table">
      <thead>
        <tr>
          <th>Name</th>
          <th>Size</th>
          <th>Duration</th>
          <th>Language</th>
          <th>Status</th>
          <th>Uploaded</th>
          <th className="actions-col">Actions</th>
        </tr>
      </thead>
      <tbody>
        {items.map((item) => {
          const reason = unavailableReason(item);
          return (
            <tr key={item.id}>
              <td className="name-cell" title={item.original_filename}>
                {item.original_filename}
              </td>
              <td>{formatBytes(item.size_bytes)}</td>
              <td>{formatDuration(item.duration_seconds)}</td>
              <td>{formatLanguage(item.language, item.requested_language)}</td>
              <td>
                <StatusBadge status={item.status} />
                {item.status === "processing" && (
                  <div
                    className="row-progress"
                    role="progressbar"
                    aria-label="Transcription progress"
                    aria-valuemin={0}
                    aria-valuemax={100}
                    aria-valuenow={item.progress ?? 0}
                  >
                    <div className="row-progress-track">
                      <div
                        className="row-progress-bar"
                        style={{ width: `${item.progress ?? 0}%` }}
                      />
                    </div>
                    <span className="muted small">{item.progress ?? 0}%</span>
                  </div>
                )}
                {item.error_message && (
                  <div className={item.status === "failed" ? "error small" : "muted small"}>
                    {item.error_message}
                  </div>
                )}
              </td>
              <td>{formatDate(item.created_at)}</td>
              <td>
                {/* The flex layout lives on this inner div: making the <td> itself a flex
                    container breaks table-cell sizing and borders. */}
                <div className="actions">
                  <ActionIcon
                    label="View transcript"
                    disabledReason={reason}
                    onClick={() => onView(item)}
                  >
                    <EyeIcon />
                  </ActionIcon>
                  <ActionIcon
                    label="Download as txt"
                    disabledReason={reason}
                    href={api.downloadUrl(item.id, "txt")}
                  >
                    <DownloadIcon />
                  </ActionIcon>
                  <ActionIcon
                    label="Download as srt"
                    disabledReason={reason}
                    href={api.downloadUrl(item.id, "srt")}
                  >
                    <CaptionsIcon />
                  </ActionIcon>
                  <button
                    className="link-button danger"
                    onClick={() => onDelete(item)}
                    disabled={item.status === "processing"}
                    title={
                      item.status === "processing" ? "Cannot delete while processing" : "Delete"
                    }
                  >
                    Delete
                  </button>
                </div>
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}
