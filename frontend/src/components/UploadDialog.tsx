import { useEffect, useRef, useState, type DragEvent } from "react";
import { api, ApiError } from "../api";
import { formatBytes } from "../format";
import type { Languages } from "../types";
import { Modal } from "./Modal";

// Mirrors the server's limits for fast feedback. The server remains the authority.
const ALLOWED_EXTENSIONS = [
  ".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma", ".aiff", ".aif",
  ".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v",
]; // prettier-ignore
const MAX_UPLOAD_BYTES = 500 * 1024 * 1024;

function validate(file: File): string | null {
  const name = file.name.toLowerCase();
  if (!ALLOWED_EXTENSIONS.some((ext) => name.endsWith(ext))) {
    return `Unsupported file type. Allowed: ${ALLOWED_EXTENSIONS.join(", ")}`;
  }
  if (file.size === 0) return "The file is empty.";
  if (file.size > MAX_UPLOAD_BYTES) {
    return `File is too large (${formatBytes(file.size)}). Limit is ${formatBytes(MAX_UPLOAD_BYTES)}.`;
  }
  return null;
}

interface Props {
  onClose: () => void;
  onUploaded: () => void;
}

export function UploadDialog({ onClose, onUploaded }: Props) {
  const [file, setFile] = useState<File | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [progress, setProgress] = useState<number | null>(null);
  const [dragging, setDragging] = useState(false);
  const [languages, setLanguages] = useState<Languages | null>(null);
  // "" = let the server use its default (also the fallback if the language list cannot load).
  const [language, setLanguage] = useState("");
  const inputRef = useRef<HTMLInputElement>(null);
  const uploading = progress !== null;

  useEffect(() => {
    api
      .languages()
      .then((loaded) => {
        setLanguages(loaded);
        setLanguage(loaded.default);
      })
      .catch(() => setLanguages(null)); // upload still works with the server default
  }, []);

  const choose = (candidate: File | undefined) => {
    if (!candidate) return;
    const problem = validate(candidate);
    setError(problem);
    setFile(problem ? null : candidate);
  };

  const onDrop = (event: DragEvent) => {
    event.preventDefault();
    setDragging(false);
    if (!uploading) choose(event.dataTransfer.files[0]);
  };

  const submit = async () => {
    if (!file) return;
    setError(null);
    setProgress(0);
    try {
      await api.upload(file, language, setProgress);
      onUploaded();
      onClose();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Upload failed.");
      setProgress(null);
    }
  };

  return (
    <Modal title="Upload a media file" onClose={uploading ? () => {} : onClose}>
      <div
        className={`dropzone${dragging ? " dropzone-active" : ""}`}
        onDragOver={(event) => {
          event.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={onDrop}
        onClick={() => !uploading && inputRef.current?.click()}
      >
        <input
          ref={inputRef}
          type="file"
          hidden
          accept={ALLOWED_EXTENSIONS.join(",")}
          onChange={(event) => choose(event.target.files?.[0])}
        />
        {file ? (
          <p>
            <strong>{file.name}</strong>
            <br />
            <span className="muted">{formatBytes(file.size)}</span>
          </p>
        ) : (
          <p>
            Drag a file here, or <u>browse</u>
            <br />
            <span className="muted">Audio or video, up to {formatBytes(MAX_UPLOAD_BYTES)}</span>
          </p>
        )}
      </div>

      {languages && (
        <label className="field">
          <span>Language spoken in the file</span>
          <select
            value={language}
            onChange={(event) => setLanguage(event.target.value)}
            disabled={uploading}
          >
            {languages.items.map((option) => (
              <option key={option.code} value={option.code}>
                {option.name}
              </option>
            ))}
          </select>
          <span className="muted small">
            Choosing the correct language is more accurate than auto-detect. If your choice does
            not match the audio, the transcript may be a mistranslation.
          </span>
        </label>
      )}

      {uploading && (
        <div className="progress" aria-label="Upload progress">
          <div className="progress-bar" style={{ width: `${Math.round(progress * 100)}%` }} />
        </div>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}

      <footer className="modal-footer">
        <button className="button" onClick={onClose} disabled={uploading}>
          Cancel
        </button>
        <button className="button button-primary" onClick={submit} disabled={!file || uploading}>
          {uploading ? `Uploading ${Math.round(progress * 100)}%` : "Upload & transcribe"}
        </button>
      </footer>
    </Modal>
  );
}
