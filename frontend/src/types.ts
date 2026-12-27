export type TranscriptionStatus = "queued" | "processing" | "completed" | "failed";

export type TranscriptFormat = "txt" | "srt";

export interface Transcription {
  id: string;
  original_filename: string;
  size_bytes: number;
  status: TranscriptionStatus;
  error_message: string | null;
  /** 0-100 while processing, null otherwise. */
  progress: number | null;
  /** What the user asked for ('auto' = detect). */
  requested_language: string;
  /** What Whisper detected/used (set once completed). */
  language: string | null;
  duration_seconds: number | null;
  created_at: string;
  /** Bumped on every change; used to ignore live updates older than what we already have. */
  updated_at: string;
  completed_at: string | null;
}

export interface TranscriptionDetail extends Transcription {
  text: string | null;
  segments: { start: number; end: number; text: string }[] | null;
}

export interface TranscriptionList {
  items: Transcription[];
  total: number;
}

export interface LanguageOption {
  code: string;
  name: string;
}

export interface Languages {
  default: string;
  items: LanguageOption[];
}
