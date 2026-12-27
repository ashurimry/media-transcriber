import { useState } from "react";
import { api, ApiError } from "../api";
import type { Transcription } from "../types";
import { Modal } from "./Modal";

interface Props {
  transcription: Transcription;
  onClose: () => void;
  /** Called after the transcription was deleted successfully. */
  onDeleted: () => void;
}

export function ConfirmDeleteDialog({ transcription, onClose, onDeleted }: Props) {
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const confirm = async () => {
    setDeleting(true);
    setError(null);
    try {
      await api.remove(transcription.id);
      onDeleted();
      onClose();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not delete.");
      setDeleting(false);
    }
  };

  return (
    <Modal title="Delete transcription?" onClose={deleting ? () => {} : onClose}>
      <p className="confirm-text">
        <strong>{transcription.original_filename}</strong> and its transcript will be permanently
        deleted. This cannot be undone.
      </p>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <footer className="modal-footer">
        <button className="button" onClick={onClose} disabled={deleting}>
          Cancel
        </button>
        <button className="button button-danger" onClick={confirm} disabled={deleting}>
          {deleting ? "Deleting…" : "Delete"}
        </button>
      </footer>
    </Modal>
  );
}
