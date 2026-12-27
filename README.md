# Media Transcriber

Upload an audio or video file, get a transcript back. A small web UI lists every upload with its
status, size and name, shows live transcription progress, lets you pick the spoken language at
upload, and lets you view or download the transcript (`.txt` / `.srt`).

* **Transcription engine:** [Whisper](https://github.com/openai/whisper) via
  [faster-whisper](https://github.com/SYSTRAN/faster-whisper). Weights come from Hugging Face
  ([`Systran/faster-whisper-small`](https://huggingface.co/Systran/faster-whisper-small) by
  default; any faster-whisper model works).
* **Backend:** Python 3.12, FastAPI, SQLAlchemy on **Postgres 16** (SQLite also works for local dev and tests), RQ (Redis queue).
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
| `WHISPER_CPU_THREADS` | `0` | CPU threads Whisper may use (`0` = all cores). Lower it to keep your machine responsive. |
| `WHISPER_COMPUTE_TYPE` | `int8` | Quantisation: `int8` is fastest/smallest on CPU, `float32` is the most accurate and slowest. |
| `FFMPEG_TIMEOUT_SECONDS` | `600` | Time limit for a single ffprobe/ffmpeg call; exceeding it is treated as a transient failure and retried. Raise for very long media. |
| `MAX_UPLOAD_MB` | `250` | Upload size limit in MiB. **Also change `client_max_body_size` in `frontend/nginx.conf` and `MAX_UPLOAD_BYTES` in `frontend/src/components/UploadDialog.tsx` if you raise it** (the limit is repeated in those three places). |
| `MAX_MEDIA_DURATION_SECONDS` | `3600` | Longer media is rejected by the worker (after probing, so the check does not depend on file size). Memory use grows with duration: budget roughly 1 GB per hour of audio on top of the model. |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | `transcriber` | Credentials for the bundled Postgres. It is **not published on a host port** (only the API and worker can reach it), so the defaults are fine locally; change the password for anything shared. The data volume keeps the password it was first created with, so after changing it run `docker compose down -v`. |
| `UI_PORT` / `API_PORT` | `8080` / `8000` | Host ports, in case something else already uses them. |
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
                               Postgres + uploads ◄──────────────────  RQ worker
                          (uploads: shared volume)               ffmpeg → faster-whisper
```

1. `POST /api/transcriptions` streams the file to disk, inserts a row (`queued`), enqueues the
   row id on Redis and returns `202` immediately. Transcription takes a while, so the request
   never waits for it.
2. The worker claims the row (`queued → processing`), validates the media with `ffprobe`, decodes
   it to 16 kHz mono WAV with `ffmpeg`, runs Whisper and stores text + timestamped segments
   (`→ completed`, or `→ failed` with a reason).
3. Every state change (and throttled progress) is published to Redis; the API relays those to
   browsers over **Server-Sent Events** (`GET /api/events`), so the table and progress bar update
   live. Polling remains as a fallback (see below).

**The database is the source of truth; Redis only carries "please process row X".** If Redis
loses a message, the row is still there and is recovered (see below).

### Live updates: SSE, with polling as the safety net

```
worker / API ──publish──► Redis pub/sub ──► GET /api/events ──SSE──► browser (EventSource)
```

**Why SSE and not WebSocket?** Traffic is one-way (server → browser); uploads and deletes are
ordinary requests. SSE is plain HTTP, reconnects automatically, and passes through proxies
without an upgrade handshake. WebSocket's two-way channel would be paid for and never used.

How it stays correct:

* **Events are hints; the database is the truth.** Redis pub/sub does not replay, so the UI
  re-fetches the full list on every (re)connect, and merges it with live events by each row's
  `updated_at`, so a stale event (e.g. the API's "queued" arriving after the worker's
  "processing") can never overwrite newer state.
* **Polling is the fallback.** If the stream is down the UI polls (5 s, backing off to 30 s;
  paused in a hidden tab). Even while the stream is up it polls at the slowest rate, so a stream
  that silently stalls cannot leave the page stale. `EventSource` does not retry after an HTTP
  error (e.g. 503 while Redis is down), so the UI reconnects itself with backoff.
* **Heartbeat** comment every 15 s keeps idle connections alive through proxies.
* **Cleanup:** each browser holds one Redis subscription, released on disconnect (the cleanup is
  shielded from task cancellation: otherwise Starlette's cancel-on-disconnect would interrupt it).
* **nginx** must not buffer the stream: `proxy_buffering off` and a long `proxy_read_timeout`
  for `/api/events` (see `frontend/nginx.conf`), plus an `X-Accel-Buffering: no` header from the API.

Limits: events are broadcast to every connected client (fine for a single user; with auth they
would need scoping per user). `EventSource` cannot send custom headers, so token auth would need
cookies or a fetch-based stream. Browsers cap HTTP/1.1 connections per origin (~6), which many
open tabs could exhaust.

### Failure handling

| Situation | Outcome |
|---|---|
| Bad input: not media, no audio track, undecodable, too long | Row `failed` with a readable reason. **Not retried** (retrying cannot help). |
| Transient error: ffmpeg timeout/crash, out of memory, model load error | Row goes back to `queued`, retried with backoff (10 s, 30 s, 60 s) up to `JOB_MAX_RETRIES`, then `failed` with a generic message. Details stay in the logs. |
| Worker killed mid-job | RQ re-queues abandoned jobs; on boot the worker also resets rows stuck in `processing`. |
| Redis restarted / lost data | Redis runs with AOF persistence. On boot the worker re-enqueues any `queued` row that has no live job. |
| Redis down at upload time | `503`; the uploaded file and row are removed, so nothing is left half-created. |
| Duplicate delivery | Harmless: the `queued → processing` claim is an atomic conditional `UPDATE`; only one run wins. |
| Disk full during an upload | The framework fails while spooling the body; the API answers `400` (`bad_request`) with a message naming an interrupted upload or a full disk. No partial file is left, and the API keeps working. |
| Disk full or out of memory during transcription | ffmpeg fails for a reason that is not the file's fault, so it is classified as transient: the job is retried with backoff and is never marked "not a valid audio/video file". |
| Job completes | The worker removes the uploaded original right after saving the transcript (best effort: a failed delete is logged and never fails the job). Failed jobs keep theirs. |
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
| `GET` | `/api/events` | live updates (Server-Sent Events): `updated` / `deleted`, `: heartbeat` every 15 s |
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

Outside Docker the database defaults to a SQLite file in `backend/data/`, which needs no setup. To
use Postgres instead, set `DATABASE_URL=postgresql+psycopg://user:password@host:5432/dbname` for
both the API and the worker.

## Tests

```bash
cd backend
pytest                       # unit/API tests on a throwaway SQLite file; no Redis, ffmpeg or model needed
ruff check . && ruff format --check .

# The same suite against Postgres (it truncates the `transcriptions` table between tests):
docker run -d --name pg-test -e POSTGRES_USER=test -e POSTGRES_PASSWORD=test -e POSTGRES_DB=test -p 55432:5432 postgres:16-alpine
TEST_DATABASE_URL=postgresql+psycopg://test:test@localhost:55432/test pytest

# Real RQ + real Redis (retries, scheduler, reconciliation); opt-in:
TEST_REDIS_URL=redis://localhost:6379/15 pytest tests/integration

# Full end-to-end against the running Docker stack (real nginx, ffmpeg and Whisper); opt-in:
docker compose up -d --build
E2E_BASE_URL=http://localhost:8080 pytest tests/e2e -v

cd ../frontend
npm test && npm run typecheck && npm run build
```

Unit tests replace Redis, ffmpeg and Whisper with fakes, so they run anywhere. Setting
`TEST_DATABASE_URL` runs the *same* tests on Postgres, including a concurrent-startup test and
a concurrent-delivery test (eight workers racing for one job: exactly one wins). The integration
tests use a real Redis with fake ffmpeg/Whisper. The e2e tests use nothing fake: they upload a
3-second spoken fixture (`backend/tests/e2e/fixtures/hello.wav`, synthetic speech) and assert on
the transcript, the downloads, the failure path for non-media files, deletion, and that progress/delete events are
pushed live through nginx (which would time out if the proxy buffered the stream).

### CI

`.github/workflows/ci.yml` runs on every push and PR: backend (lint, unit tests, and the
real-Redis integration tests), frontend (typecheck, tests, build), then an e2e job that builds
the compose stack with the `tiny` model (for speed) and runs `tests/e2e`. The backend job runs the unit suite twice,
once on SQLite and once on a Postgres service container.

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
* **Postgres with default local credentials** (`transcriber`/`transcriber`), reachable only from
  inside the compose network. The test suite runs against both SQLite and Postgres, so the
  models and queries are verified on each.
* **Schema via `create_all`**, no migrations (Alembic would be the next step). `create_all` is
  guarded by a Postgres advisory lock, because the API and worker both run it at startup (without
  the lock, concurrent boots fail with a `UniqueViolation`; there is a test for it). It does not
  alter existing tables, so after pulling a change that adds columns, reset the dev data with
  `docker compose down -v`.
* **Uploads on local disk.** The original is deleted as soon as its transcript is saved
  (everything afterwards, view/.txt/.srt, comes from the database, and a retry needs the file only
  until the job succeeds). Uploads of **failed** jobs are kept for inspection until the row is
  deleted, and there is no retention sweep. Consequence: no "re-transcribe with another language"
  without re-uploading. Production: object storage plus a retention policy.
* **Content validation happens in the worker.** The API only checks extension and size, so a
  renamed text file is accepted and then shows up as `failed: not a valid audio/video file`.
* **Uploads are written to disk twice.** Starlette's multipart parser spools the file to an
  anonymous temp file (in the API container's `/tmp`) before our handler runs; the storage layer
  then copies it, in 1 MiB chunks and enforcing the size limit, to the data volume. Memory stays
  flat (measured ~85 MB on a ~500 MB upload), but each upload briefly needs 2x its size on disk.
  The early `Content-Length` check rejects oversized requests before any of this starts;
  requests without `Content-Length` (chunked) rely on the proxy's limit (nginx
  `client_max_body_size`). In production a presigned upload straight to object storage removes
  both copies from the API.
* **Limits are conservative defaults** (250 MiB upload, 1 hour of audio). Upload size and media
  duration are separate: duration decides memory and time, size decides disk and upload time. I
  measured the API upload path near 500 MiB and a worker run on a 2.9 h file, but not a large
  real-speech file through the full Docker stack, so larger limits are untested there.
* **Table is not paginated in the UI** (it loads the 200 newest); the API supports `limit/offset`.
* **28 languages offered** (a curated subset of Whisper's ~99) to keep the dropdown usable. The
  model size matters a lot: `small` is fine for major languages, weak for rare ones.
* **Progress is throttled** to one database write per second, so the bar moves in ~1 s steps.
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
