import type {
  Languages,
  Transcription,
  TranscriptionDetail,
  TranscriptionList,
  TranscriptFormat,
} from "./types";

const BASE = "/api";

/** An error response from the API (``{"error": {code, message, request_id}}``). */
export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code: string,
    readonly requestId?: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

function toApiError(status: number, body: unknown): ApiError {
  const error = (body as { error?: { code?: string; message?: string; request_id?: string } })
    ?.error;
  return new ApiError(
    error?.message ?? `Request failed (HTTP ${status}).`,
    status,
    error?.code ?? "unknown_error",
    error?.request_id,
  );
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${BASE}${path}`, init);
  } catch {
    throw new ApiError("Cannot reach the server. Check your connection.", 0, "network_error");
  }
  if (response.status === 204) return undefined as T;
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) throw toApiError(response.status, body);
  return body as T;
}

export const api = {
  /** Server-Sent Events stream of row changes. */
  eventsUrl: `${BASE}/events`,

  list: (signal?: AbortSignal) =>
    request<TranscriptionList>("/transcriptions?limit=200", { signal }),

  languages: () => request<Languages>("/languages"),

  get: (id: string) => request<TranscriptionDetail>(`/transcriptions/${id}`),

  remove: (id: string) => request<void>(`/transcriptions/${id}`, { method: "DELETE" }),

  downloadUrl: (id: string, format: TranscriptFormat) =>
    `${BASE}/transcriptions/${id}/download?format=${format}`,

  /** Uses XHR rather than fetch because fetch cannot report upload progress. */
  upload: (
    file: File,
    language: string,
    onProgress: (fraction: number) => void,
  ): Promise<Transcription> =>
    new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `${BASE}/transcriptions`);
      xhr.responseType = "json";

      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable) onProgress(event.loaded / event.total);
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) resolve(xhr.response as Transcription);
        else reject(toApiError(xhr.status, xhr.response));
      };
      xhr.onerror = () =>
        reject(new ApiError("Upload failed. Check your connection.", 0, "network_error"));
      xhr.onabort = () => reject(new ApiError("Upload cancelled.", 0, "aborted"));

      const form = new FormData();
      form.append("file", file);
      form.append("language", language);
      xhr.send(form);
    }),
};
