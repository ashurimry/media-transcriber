# Media Transcriber

Upload an audio or video file and get a transcript back. A small web UI lists every upload with
its status, size and name, shows live transcription progress, lets you pick the spoken language,
and lets you view or download the transcript as `.txt` or `.srt`.

## Contents

1. [Overview](#overview)
2. [Prerequisites](#prerequisites)
3. [Quick start](#quick-start-docker) and [Troubleshooting](#troubleshooting)
4. [Using the app](#using-the-app)
5. [Configuration](#configuration)
6. [API](#api)
7. [How it works](#how-it-works) and [Project layout](#project-layout)
8. [Tests and CI](#tests)
9. [Assumptions and shortcuts](#assumptions-and-shortcuts)
10. [What I would add for a real production deployment](#what-i-would-add-for-a-real-production-deployment)

## Overview

**What it does**

* Drag and drop (or browse for) an audio or video file, up to 250 MiB and one hour of audio.
* Watch it move through *Queued → Processing → Completed* with a live progress bar.
* Choose the spoken language per upload, or let the model detect it (28 common languages).
* View the transcript, download it as `.txt` or timestamped `.srt` subtitles, or delete it.

**Built with**

* **Transcription engine:** [Whisper](https://github.com/openai/whisper) through
  [faster-whisper](https://github.com/SYSTRAN/faster-whisper). The weights come from Hugging Face
  ([`Systran/faster-whisper-small`](https://huggingface.co/Systran/faster-whisper-small) by
  default; any faster-whisper model works).
* **Backend:** Python 3.12, FastAPI, SQLAlchemy on **Postgres 16** (SQLite also works for local
  development and tests), RQ on Redis for the job queue.
* **Frontend:** React and TypeScript (Vite), served by nginx.
* **Packaging:** Docker Compose runs everything (Postgres, Redis, API, worker, UI).

**Scope.** CPU only (no GPU support), a single user with no authentication, and one worker that
processes one job at a time. These and the other deliberate shortcuts are listed in
[Assumptions and shortcuts](#assumptions-and-shortcuts); what a real deployment would add is in
[the production roadmap](#what-i-would-add-for-a-real-production-deployment).

## Prerequisites

### To run the app (the Docker path)

You only need **Docker**. Python, Node, ffmpeg, Redis and Postgres all run inside containers.

| Requirement | Details |
|---|---|
| **Docker** with **Compose v2** | Docker Desktop (macOS, Windows) or Docker Engine plus the Compose plugin (Linux). Developed and tested with Docker 28 and Compose 2.39. Check with `docker --version` and `docker compose version`. |
| **Memory for Docker** | About **4 GB** available to Docker (8 GB is comfortable). Transcription memory grows with the length of the audio: budget roughly 1 GB per hour of audio on top of the model. Docker Desktop: *Settings → Resources*. |
| **Disk space** | About **5 GB** free. The worker image is ~2.2 GB (it contains the Whisper `small` model), the API image ~0.3 GB, the UI image ~0.1 GB, plus the Postgres and Redis images and your uploads. |
| **Internet access (first build only)** | The build pulls base images and packages and downloads the Whisper weights (~460 MB for `small`) from Hugging Face. Afterwards the worker runs fully offline. |
| **Free ports** | `8080` (UI) and `8000` (API). Both can be changed, see [Troubleshooting](#troubleshooting). |
| **Platform** | Linux and macOS, on `amd64` or `arm64` (CI runs `amd64`; the app was developed on Apple Silicon). Windows should work through Docker Desktop with WSL 2, but I have not tried it. |

### To run the tests or change the code

Only needed if you want to run the test suites yourself; running the app needs just Docker.
Which tool you need depends on the suite:

| I want to… | I need |
|---|---|
| Run the backend unit tests | **Python 3.11+** (3.12 in the images, 3.13 also works). Nothing else: Redis, ffmpeg and the model are replaced by fakes. |
| Run the frontend tests, typecheck or build | **Node 20+** and npm |
| Run the Redis integration tests | the above plus a running **Redis 7** (`brew install redis` or `sudo apt install redis-server`) |
| Run the same tests against Postgres | a **Postgres 16**; the easiest way is a throwaway `docker run`, see [Tests](#tests) |
| Run the end-to-end tests | **Docker** (they drive the real stack through nginx) |

## Quick start (Docker)

```bash
git clone https://github.com/ashurimry/media-transcriber.git
cd media-transcriber
docker compose up --build
```

The first build takes a few minutes: it downloads the images, installs the dependencies and bakes
the Whisper model into the worker image, so the first transcription does not wait on a download.
Later starts take seconds. When the log settles, open:

* **UI:** <http://localhost:8080>
* **API docs (Swagger):** <http://localhost:8000/docs>

Check that everything is up:

```bash
curl http://localhost:8000/api/health/ready
# {"status":"ok","checks":{"database":"ok","queue":"ok"}}
```

Then upload a file in the UI (see [Using the app](#using-the-app)) and watch a transcription happen:

```bash
docker compose logs -f worker        # follow the worker
docker compose down                  # stop (your data stays in Docker volumes)
docker compose down -v               # stop and delete ALL data (database, uploads, queue)
```

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `Cannot connect to the Docker daemon` | Docker is not running. Start Docker Desktop (or the Docker service) and retry. |
| `port is already allocated` / `address already in use` | Something else uses 8080 or 8000. Pick other ports: `UI_PORT=8081 API_PORT=8001 docker compose up --build` (or set them in `.env`). |
| Uploads sit at **Queued** | The worker is busy with an earlier job, or still loading the model on its first job. Check `docker compose logs -f worker`. There is one worker and it runs one job at a time. |
| Jobs fail on long files, or the worker restarts | Docker may be out of memory (memory grows with audio length). Raise Docker's memory limit, or lower `MAX_MEDIA_DURATION_SECONDS`. |
| A file is rejected | Check the limits: 250 MiB, one hour of audio, and the supported formats listed under [Using the app](#using-the-app). The message says which one. |
| Errors about missing columns or tables after pulling an update | The schema changed and there are no migrations. Reset the dev data: `docker compose down -v`, then `docker compose up --build`. |
| Changed `WHISPER_MODEL` but nothing changed | It is a build-time setting. Rebuild the worker: `docker compose build worker`. |
| Changed `POSTGRES_PASSWORD` and the app cannot connect | The database volume keeps the password it was first created with. `docker compose down -v` recreates it. |

## Using the app

1. Open <http://localhost:8080> and click **Upload new file** (or drag a file onto the dialog).
2. Pick the **language spoken in the file**. Choosing the right language is more accurate than
   auto-detect. A wrong choice is not an error: the transcript may come out as a garbled
   mistranslation, so only pick a language you are sure of.
3. The file appears in the table as **Queued**, then **Processing** with a progress bar, then
   **Completed** (or **Failed**, with the reason shown under the status).
4. For a completed row, use the icons: the **eye** shows the transcript, the **download** icons
   save it as `.txt` (plain text) or `.srt` (subtitles with timestamps). **Delete** removes the
   row and its data. Icons are greyed out while a job is not completed.

Very short files can go from *Queued* to *Completed* between two screen updates, so you may never
see the *Processing* state for them; longer files show it clearly.

Supported inputs: `mp3 wav m4a aac flac ogg opus wma aiff aif mp4 mov mkv webm avi m4v`
(any container ffmpeg can decode; for video only the audio track is used).

## Configuration

Everything has a sensible default, so you can skip this on a first run. To change a setting,
copy `.env.example` to `.env` in the project root (Docker Compose reads it automatically) and
edit it. The most useful settings:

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
| `DATABASE_URL` | built from `POSTGRES_*` | SQLAlchemy URL. Docker Compose builds it for you; if it is unset the app falls back to a SQLite file in the data directory, which is what the unit tests use. |
| `UI_PORT` / `API_PORT` | `8080` / `8000` | Host ports, in case something else already uses them. |
| `JOB_MAX_RETRIES` | `3` | Retries after the first attempt, for transient errors only. |
| `JOB_TIMEOUT_SECONDS` | `3600` | Per-attempt time limit. |
| `LOG_LEVEL` / `LOG_JSON` | `INFO` / `false` | `LOG_JSON=true` emits one JSON object per line. |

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

## How it works

### Architecture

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

## Project layout

```
backend/
  app/
    main.py              app factory: wiring, error handlers, middleware order
    config.py            settings from environment variables, validated at startup
    api/
      routes.py          HTTP endpoints (thin: validate, call the service, return)
      middleware.py      request ids + access log, early request-size guard
    services/
      transcription_service.py   the use-cases: create, list, get, download, delete
      storage.py                 the only code that touches the uploads folder
      job_queue.py               RQ wrapper: enqueue and the retry policy
    worker/
      main.py            worker entry point: wires everything together, runs RQ
      tasks.py           the function RQ calls for each job
      processor.py       one job: claim -> probe -> decode -> transcribe -> save
      media.py           ffprobe / ffmpeg wrappers (and which failures are retryable)
      transcriber.py     faster-whisper wrapper
      reconcile.py       startup recovery after a crash or a Redis wipe
    events.py            live updates: publisher, SSE framing, the stream loop
    models.py            the one table (Transcription) and its status enum
    schemas.py           API and event data shapes (Pydantic)
    database.py          engine, sessions, schema creation
    languages.py         the supported languages
    formatting.py        .txt / .srt rendering
    errors.py            exception types
    logging_config.py    log format and request/job context
  tests/                 unit + API tests (fakes), integration/ (real Redis), e2e/ (real stack)
frontend/
  src/                   React app: API client, the useTranscriptions hook (SSE + polling),
                         event/merge logic, and the components
  nginx.conf             serves the UI, proxies /api, unbuffered stream for /api/events
docker-compose.yml       postgres, redis, api, worker, frontend
.github/workflows/ci.yml lint + tests on SQLite and Postgres + the Docker end-to-end run
```

## Tests

One-time setup (the unit tests need no Redis, ffmpeg or Whisper model):

```bash
cd backend && python3 -m venv .venv && source .venv/bin/activate && pip install -e ".[dev]"
cd ../frontend && npm install
```

Then, from the project root:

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

## What I would add for a real production deployment

The list above is what I *knowingly skipped*. This is the roadmap for turning the service into
something I would run for paying users, grouped by area and roughly in priority order inside
each. Nothing here is built; each item names the problem it solves.

### Target architecture

```
Browser ──presigned PUT──► Object storage (S3)  ◄── worker downloads to local scratch, processes
   │                            ▲  lifecycle rule deletes originals after N days
   └──► CDN / load balancer ──► API (N stateless replicas) ──► Postgres (managed, HA, PITR backups)
                                   │
                                   └──► Queue (SQS or Redis) ──► Workers (autoscaled on queue age;
                                                                   GPU nodes optional)
        live updates: workers/API publish to Redis pub/sub (or SNS) ──► API ──SSE──► browsers
```

### Security and access control
| Gap today | Why it matters | What I would do |
|---|---|---|
| No authentication; anyone who can reach the API sees every transcript | Transcripts are personal data | OIDC/JWT login, a `user_id` on every row, filtered in **every** query (list, get, download, delete) and on the SSE stream. Note `EventSource` cannot send an `Authorization` header: use a cookie session or a fetch-based stream. |
| No rate limits or quotas | One client can queue hundreds of files and starve everyone | Per-user limits on uploads per day, concurrent jobs and total stored bytes; `429` with `Retry-After` |
| Uploads are trusted after an extension check | Malicious or malformed files reach ffmpeg | Virus scan on upload, run ffmpeg with CPU/memory limits and no network (sandboxed container or seccomp profile) |
| Default database credentials | Fine on a private compose network, not elsewhere | Secrets from a secrets manager, rotated; TLS to Postgres and Redis |
| Dependencies are version *ranges* (no backend lockfile) | Builds are not reproducible | Lockfile (`uv lock` / `pip-compile`), Dependabot, `pip-audit` / `npm audit` and an image scan (Trivy) in CI |
| Stock nginx image for the UI | Runs more privileged than needed | Unprivileged nginx image, read-only root filesystem, security headers (CSP, HSTS) behind a TLS-terminating load balancer |

*Already in place:* the API and worker containers run as a non-root user; the database is not
published on a host port; uploaded names are never used to build file paths.

### Storage and data
- **Object storage (S3) with presigned uploads.** The browser uploads straight to the bucket, so
  the API never carries gigabytes and nothing is written to disk twice. The worker downloads to
  local scratch space, because ffmpeg needs a real, seekable file. `UploadStorage` is the seam to
  replace; the worker's `path_for` use needs an extra "fetch to temp" step.
- **Retention.** A bucket lifecycle rule for originals, plus a sweep for failed rows. Today the
  original is deleted on success but failed uploads stay until the row is deleted.
- **Alembic migrations** run as a one-shot job (a compose service or a Kubernetes init job)
  *before* the app starts. That removes today's startup `create_all` plus advisory lock, lets the
  app connect with restricted credentials, and ends the "`docker compose down -v` after schema
  changes" workaround.
- **Managed Postgres** with automated backups, point-in-time recovery and a connection pooler
  (PgBouncer) once there are many API replicas.
- **Privacy:** transcripts of speech are personal data. Add data-deletion on request, an audit
  log, encryption at rest, and a documented retention period.

### Scale and throughput
- **More than one worker.** Today recovery assumes a single worker (it resets every `processing`
  row at boot). Replace that with a per-row **heartbeat lease**: workers stamp their rows, and
  only rows whose lease expired are re-queued. Then workers can scale out safely.
- **Autoscale on queue age** (not CPU), scale to zero when idle, spot instances for cost.
- **GPU workers** (`float16`, batched inference) are an order of magnitude faster than CPU for
  the larger models; CPU stays as the fallback tier.
- **Split long files into chunks** so one job can be parallelised, progress becomes real, and a
  crash loses minutes instead of the whole file. This also removes the current linear memory
  growth (faster-whisper decodes the whole audio into RAM).
- **Hard timeouts.** `SimpleWorker` reuses the loaded model, but RQ cannot kill a job stuck in
  native code. Run inference in a supervised subprocess (or a separate inference service) so a
  hung job can be killed without losing the model for the next one.
- **Backpressure and priorities:** a cap on queue length, separate queues for short and long
  jobs, job cancellation, and a queue position / ETA in the UI.

### Reliability
- **Dead-letter queue and alerting** for jobs that exhaust their retries (today they are only
  marked `failed`).
- **Crash-loop guard.** A job that gets the worker OOM-killed is re-queued by the boot-time
  recovery with a fresh retry budget and can repeat forever. Recovery should honour `attempts`.
- **Idempotent uploads** (client-supplied key) so a retried request cannot create a duplicate.
- **Graceful drain on shutdown:** on `SIGTERM` finish or hand back the current job; the 30 s
  compose grace period is shorter than a long transcription.
- **Resumable uploads** (tus or S3 multipart) for flaky networks and large files.
- **Multi-AZ** Postgres and Redis, and a worker heartbeat in the readiness checks.

### Observability
- **Metrics (Prometheus/OpenTelemetry):** queue depth and oldest-job age, job duration and
  *realtime factor* per model, failures by reason, API latency and error rate, disk usage.
- **Tracing:** propagate the request id into the job (it is logged today, but not carried across
  the queue) and ship traces with OpenTelemetry.
- **Dashboards and alerts** on queue age, failure rate, worker liveness and disk free space (a
  full disk is the one failure today's handling only partly covers).
- **Error tracking** (Sentry) on API, worker and browser; logs already support JSON output
  (`LOG_JSON=true`) for an aggregator.

### Product
- **Re-transcribe / retry** a finished or failed job with another language or model (would need
  retention of the original).
- **Language-mismatch warning:** detect the language before transcribing and warn when it differs
  from the user's choice, since Whisper silently produces a mistranslation when forced.
- **More output:** word-level timestamps, speaker diarisation, translation, VTT/DOCX export,
  an in-browser editor and a timestamped transcript viewer (the segments are already stored).
- **Integrations:** API keys, webhooks when a job completes, batch upload.
- **UI:** pagination, search and sort, accessibility audit, i18n, and **browser end-to-end tests**
  (Playwright), which this project does not have.

### Delivery and operations
- Build and push images from CI, scan them, and deploy through staging to production with
  infrastructure as code (Terraform/Helm) and versioned releases.
- **Load and soak tests** (k6): many concurrent large uploads, a long queue, a worker killed
  mid-job. So far large files were checked by hand up to ~240 MB, not under concurrency.
- **Contract tests** against the OpenAPI schema, coverage gates, pre-commit hooks.
- A **runbook**: disk full, stuck queue, Redis or Postgres failover, how to drain a worker.

### If I had one more week
1. Authentication with per-user data scoping (and the SSE implications).
2. Object storage with presigned uploads, a retention policy, and Alembic migrations.
3. Heartbeat-lease recovery so workers can scale out, plus a crash-loop guard.
4. Metrics, tracing and alerts on queue age and disk space.
5. Quotas, rate limits and a language-mismatch warning, then browser end-to-end tests.
