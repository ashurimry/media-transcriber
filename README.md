# Media Transcriber

Upload an audio or video file, get a transcript back. A small web UI lists every upload with its
status, size and name, shows live transcription progress, lets you pick the spoken language at
upload, and lets you view or download the transcript (`.txt` / `.srt`).

* **Transcription engine:** [Whisper](https://github.com/openai/whisper) via
  [faster-whisper](https://github.com/SYSTRAN/faster-whisper). Weights come from Hugging Face
  ([`Systran/faster-whisper-small`](https://huggingface.co/Systran/faster-whisper-small) by
  default; any faster-whisper model works).
* **Backend:** Python 3.12, FastAPI, SQLAlchemy (SQLite), RQ (Redis queue).
* **Frontend:** React + TypeScript (Vite), served by nginx.
* **CPU only.** There is no GPU support in this project (see [Assumptions](#assumptions-and-shortcuts)).
* **Single user, no authentication** (see [Assumptions](#assumptions-and-shortcuts)).

## Quick start (Docker)

Requires Docker with Compose v2.

```bash
docker compose up --build
```

* UI: <http://localhost:8080>
* API docs (Swagger): <http://localhost:8000/docs>

The first build downloads the Whisper model (~460 MB for `small`) and bakes it into the worker
image, so the first transcription does not wait on a download and the worker runs offline.

```bash
docker compose logs -f worker        # watch a transcription happen
docker compose down                  # stop (data kept in volumes)
docker compose down -v               # stop and delete all data
```

### Configuration

Copy `.env.example` to `.env` to override. The most useful settings:

| Variable | Default | Meaning |
|---|---|---|
| `WHISPER_MODEL` | `small` | Model size (`tiny`, `base`, `small`, `medium`, `large-v3`). **Build-time:** rebuild the worker after changing it (`docker compose build worker`). Bigger is more accurate and slower on CPU. |
| `WHISPER_LANGUAGE` | `en` | **Default** language, preselected in the upload dialog. Each upload can choose its own (28 common languages, or *Auto-detect*). Picking the language is more accurate than auto-detect, but a wrong choice is not an error: Whisper decodes into the chosen language regardless, so the transcript can be a garbled mistranslation (the UI warns about this). Accuracy is best for English and drops for low-resource languages, especially with small models. |
| `MAX_UPLOAD_MB` | `500` | Upload size limit. |
| `MAX_MEDIA_DURATION_SECONDS` | `10800` | Longer media is rejected by the worker. |
| `JOB_MAX_RETRIES` | `3` | Retries after the first attempt, for transient errors only. |
| `JOB_TIMEOUT_SECONDS` | `3600` | Per-attempt time limit. |
| `LOG_LEVEL` / `LOG_JSON` | `INFO` / `false` | `LOG_JSON=true` emits one JSON object per line. |

Supported inputs: `mp3 wav m4a aac flac ogg opus wma aiff aif mp4 mov mkv webm avi m4v`
(any container ffmpeg can decode; for video only the audio track is used).

## Architecture

```
 Browser ──► nginx (:8080) ──/api──► FastAPI (:8000) ──enqueue job id──► Redis
                                        │  ▲                                │
                                        ▼  │                                ▼
                                SQLite + uploads  ◄──────────────────  RQ worker
                                (shared volume)                  ffmpeg → faster-whisper
```

1. `POST /api/transcriptions` streams the file to disk, inserts a row (`queued`), enqueues the
   row id on Redis and returns `202` immediately. Transcription takes a while, so the request
   never waits for it.
2. The worker claims the row (`queued → processing`), validates the media with `ffprobe`, decodes
   it to 16 kHz mono WAV with `ffmpeg`, runs Whisper and stores text + timestamped segments
   (`→ completed`, or `→ failed` with a reason).
3. The UI polls `GET /api/transcriptions` **only while something is queued or processing**, and
   not while the tab is hidden. The interval starts at 5 s and backs off (5, 8, 11, 17, 25, 30 s)
   while nothing changes, then snaps back to 5 s on any status change or when you return to the
   tab. Short files can go from *queued* to *completed* between two polls, so the *processing*
   state is only visible for longer media.

**The database is the source of truth; Redis only carries "please process row X".** If Redis
loses a message, the row is still there and is recovered (see below).

### Why polling (and not WebSocket / SSE)?

The flow is one-way and slow (seconds to minutes). Polling is the simplest option that is also
the most robust: it is stateless, survives page reloads and proxies, needs no connection
management, and `GET /transcriptions` has to exist anyway as the source of truth. At this scale
(single user, a handful of jobs) its cost is negligible. SSE would be the next step if push
latency or request volume mattered: the worker would publish to Redis pub/sub and the API would
fan out an event stream, with polling kept as the fallback.

### Failure handling

| Situation | Outcome |
|---|---|
| Bad input: not media, no audio track, undecodable, too long | Row `failed` with a readable reason. **Not retried** (retrying cannot help). |
| Transient error: ffmpeg timeout/crash, out of memory, model load error | Row goes back to `queued`, retried with backoff (10 s, 30 s, 60 s) up to `JOB_MAX_RETRIES`, then `failed` with a generic message. Details stay in the logs. |
| Worker killed mid-job | RQ re-queues abandoned jobs; on boot the worker also resets rows stuck in `processing`. |
| Redis restarted / lost data | Redis runs with AOF persistence. On boot the worker re-enqueues any `queued` row that has no live job. |
| Redis down at upload time | `503`; the uploaded file and row are removed, so nothing is left half-created. |
| Duplicate delivery | Harmless: the `queued → processing` claim is an atomic conditional `UPDATE`; only one run wins. |
| Oversized upload | Rejected from `Content-Length` before the body is read (`413`), and again while streaming to disk. Partial files are deleted. |

### Debugging

* Every request gets an `X-Request-ID` (an incoming one is honoured), returned in the response
  header and in error bodies, and attached to every log line of that request.
* Every worker log line carries `transcription_id` and `attempt`.
* Errors are always `{"error": {"code", "message", "request_id"}}` with a stable `code`.
* `GET /api/health` (liveness) and `GET /api/health/ready` (database + Redis).

```
2026-12-27 11:18:19 INFO  app.worker.processor: Processing started | transcription_id=… attempt=1
2026-12-27 11:18:19 INFO  app.worker.transcriber: Transcription progress | transcription_id=… percent=40
```

## API

| Method | Path | Notes |
|---|---|---|
| `POST` | `/api/transcriptions` | multipart `file` + optional `language` (code or `auto`) → `202` + summary |
| `GET` | `/api/languages` | languages you can choose, and the server default |
| `GET` | `/api/transcriptions?limit=&offset=` | newest first; no transcript bodies; `progress` (0-100) while processing |
| `GET` | `/api/transcriptions/{id}` | includes `text` and `segments` when completed |
| `GET` | `/api/transcriptions/{id}/download?format=txt\|srt` | `409` until completed. `srt` is timestamped subtitles. |
| `DELETE` | `/api/transcriptions/{id}` | `409` while processing |
| `GET` | `/api/health`, `/api/health/ready` | probes |

```bash
curl -F file=@talk.mp3 http://localhost:8000/api/transcriptions
curl http://localhost:8000/api/transcriptions
curl -OJ "http://localhost:8000/api/transcriptions/<id>/download?format=srt"
```

## Local development (without Docker)

Requirements: Python ≥ 3.11, Node ≥ 20, Redis, and `ffmpeg` (`brew install ffmpeg redis` on macOS).

```bash
# Backend
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[worker,dev]"
cp ../.env.example .env            # optional

redis-server &                                           # terminal 1
uvicorn app.main:create_app --factory --reload           # terminal 2: API on :8000
python -m app.worker.main                                # terminal 3: worker

# Frontend (terminal 4) - proxies /api to localhost:8000
cd frontend && npm install && npm run dev                # UI on :5173
```

The worker downloads the model from Hugging Face on first use when run outside Docker.

## Tests

```bash
cd backend
pytest                       # 66 unit/API tests; no Redis, ffmpeg or model needed
ruff check . && ruff format --check .

# Real RQ + real Redis (retries, scheduler, reconciliation); opt-in:
TEST_REDIS_URL=redis://localhost:6379/15 pytest tests/integration

# Full end-to-end against the running Docker stack (real nginx, ffmpeg and Whisper); opt-in:
docker compose up -d --build
E2E_BASE_URL=http://localhost:8080 pytest tests/e2e -v

cd ../frontend
npm test && npm run typecheck && npm run build
```

Unit tests replace Redis, ffmpeg and Whisper with fakes, so they run anywhere. The integration
tests use a real Redis with fake ffmpeg/Whisper. The e2e tests use nothing fake: they upload a
3-second spoken fixture (`backend/tests/e2e/fixtures/hello.wav`, synthetic speech) and assert on
the transcript, the downloads, the failure path for non-media files, and deletion.

### CI

`.github/workflows/ci.yml` runs on every push and PR: backend (lint, unit tests, and the
real-Redis integration tests), frontend (typecheck, tests, build), then an e2e job that builds
the compose stack with the `tiny` model (for speed) and runs `tests/e2e`.

## Assumptions and shortcuts

Deliberate trade-offs made for the time budget, in rough order of importance:

* **No authentication, single user.** Anyone who can reach the API can see and delete every
  transcript. Next step: JWT auth, and a `user_id` column on `transcriptions` scoped in every query.
* **CPU only.** `device="cpu"` with `int8` quantisation. GPU would need a CUDA base image and
  `compute_type=float16`.
* **One worker, one job at a time.** Whisper already uses all cores for a single job. Startup
  reconciliation assumes a single worker (with several, one worker's boot would reset rows another
  is processing). Scaling out means a different reconciliation strategy (e.g. heartbeat-based).
* **`SimpleWorker` (no fork per job)** so the loaded model is reused between jobs. The cost: RQ
  cannot hard-kill a job stuck inside native code; the media-duration cap and the container
  restart policy are the backstop.
* **SQLite** on a shared Docker volume (WAL mode) for simplicity. Use a named volume, not a bind
  mount. For production use Postgres; the SQLAlchemy models are portable, but I have not run
  them against anything other than SQLite.
* **Schema via `create_all`**, no migrations (Alembic would be the next step). `create_all` does
  not alter existing tables, so after pulling a change that adds columns, reset the dev data with
  `docker compose down -v`.
* **Uploads on local disk**, never expired. Production: object storage plus a retention policy.
* **Content validation happens in the worker.** The API only checks extension and size, so a
  renamed text file is accepted and then shows up as `failed: not a valid audio/video file`.
* **Starlette spools uploads to a temp file before the handler runs.** The early `Content-Length`
  check bounds this, but requests without `Content-Length` (chunked) rely on the proxy's limit
  (nginx `client_max_body_size`).
* **Table is not paginated in the UI** (it loads the 200 newest); the API supports `limit/offset`.
* **28 languages offered** (a curated subset of Whisper's ~99) to keep the dropdown usable. The
  model size matters a lot: `small` is fine for major languages, weak for rare ones.
* **Progress is polled, not pushed.** The worker writes progress to the database at most once a
  second and the UI picks it up on its next poll (5 s, backing off), so the bar moves in steps.
  Server-Sent Events would make it smooth (see the polling section).
* **No speaker diarisation, no live/streaming transcription.**
* **No end-to-end browser tests.**

## Project layout

```
backend/app/
  main.py              app factory, error handlers, middleware wiring
  api/                 routes + middleware (request id, size guard)
  services/            use-cases (transcription_service), storage, queue wrapper
  worker/              ffmpeg wrapper, Whisper wrapper, job processor, RQ entry, reconciliation
  models.py schemas.py config.py database.py errors.py logging_config.py formatting.py
backend/tests/         unit + API tests; tests/integration needs Redis
frontend/src/          React app (table, upload dialog, polling hook)
docker-compose.yml     redis, api, worker, frontend
```
