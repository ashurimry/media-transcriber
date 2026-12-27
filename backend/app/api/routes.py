"""HTTP endpoints."""

import logging
import time
from typing import Annotated
from urllib.parse import quote

import anyio
from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile, status
from fastapi.responses import JSONResponse, StreamingResponse

from app.events import stream_events
from app.formatting import TranscriptFormat
from app.languages import AUTO, LANGUAGES
from app.schemas import (
    ErrorResponse,
    LanguageOption,
    LanguagesResponse,
    ReadinessResponse,
    TranscriptionDetail,
    TranscriptionList,
    TranscriptionSummary,
)
from app.services.transcription_service import TranscriptionService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api")

_ERRORS = {"model": ErrorResponse}


def get_service(request: Request) -> TranscriptionService:
    return request.app.state.service


ServiceDep = Annotated[TranscriptionService, Depends(get_service)]


@router.post(
    "/transcriptions",
    response_model=TranscriptionSummary,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Upload a media file and queue it for transcription",
    responses={400: _ERRORS, 413: _ERRORS, 415: _ERRORS, 422: _ERRORS, 503: _ERRORS},
)
def create_transcription(
    file: Annotated[UploadFile, File(description="Audio or video file.")],
    service: ServiceDep,
    language: Annotated[
        str | None,
        Form(description="Language code (see GET /api/languages) or 'auto'. Default: server's."),
    ] = None,
) -> TranscriptionSummary:
    # Sync endpoint on purpose: FastAPI runs it in a threadpool, so blocking disk I/O is fine.
    return service.create(file.file, file.filename, language)


@router.get("/languages", response_model=LanguagesResponse, summary="Languages you can choose")
def list_languages(request: Request) -> LanguagesResponse:
    return LanguagesResponse(
        default=request.app.state.default_language,
        items=[LanguageOption(code=AUTO, name="Auto-detect")]
        + [LanguageOption(code=code, name=name) for code, name in LANGUAGES.items()],
    )


@router.get("/transcriptions", response_model=TranscriptionList, summary="List transcriptions")
def list_transcriptions(
    service: ServiceDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> TranscriptionList:
    return service.list(limit=limit, offset=offset)


@router.get(
    "/transcriptions/{transcription_id}",
    response_model=TranscriptionDetail,
    summary="Get one transcription, including the transcript once completed",
    responses={404: _ERRORS},
)
def get_transcription(transcription_id: str, service: ServiceDep) -> TranscriptionDetail:
    return service.get(transcription_id)


@router.get(
    "/transcriptions/{transcription_id}/download",
    summary="Download the transcript as a file",
    responses={404: _ERRORS, 409: _ERRORS},
    response_class=Response,
)
def download_transcription(
    transcription_id: str,
    service: ServiceDep,
    format: Annotated[TranscriptFormat, Query()] = TranscriptFormat.TXT,  # noqa: A002
) -> Response:
    filename, content = service.download(transcription_id, format)
    return Response(
        content=content,
        media_type=format.media_type,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.delete(
    "/transcriptions/{transcription_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a transcription and its uploaded file",
    responses={404: _ERRORS, 409: _ERRORS},
)
def delete_transcription(transcription_id: str, service: ServiceDep) -> Response:
    service.delete(transcription_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/events",
    summary="Live updates (Server-Sent Events)",
    description=(
        "A long-lived `text/event-stream` response. Events: `updated` (data = the transcription "
        'summary, including `progress`) and `deleted` (data = `{"id": ...}`). Lines starting '
        "with `:` are heartbeats. Events are a hint only: fetch `GET /api/transcriptions` after "
        "connecting, because anything published while you were disconnected is not replayed."
    ),
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}, 503: _ERRORS},
)
async def events(request: Request) -> StreamingResponse:
    # Subscribe *before* responding so a failure is a clean 503 and no event can slip between
    # the browser seeing the connection open and the subscription being active.
    subscription = await request.app.state.event_source.subscribe()

    async def body():
        opened = time.monotonic()
        logger.info("Event stream opened")
        try:
            async for frame in stream_events(subscription, request.is_disconnected):
                yield frame
        finally:
            # On disconnect Starlette *cancels* this task, and anyio cancellation is
            # level-triggered: without the shield, the first await below would be interrupted
            # and the Redis subscription would only be released by garbage collection.
            with anyio.CancelScope(shield=True):
                await subscription.aclose()
            logger.info(
                "Event stream closed", extra={"seconds": round(time.monotonic() - opened, 1)}
            )

    return StreamingResponse(
        body(),
        media_type="text/event-stream",
        # no-transform + X-Accel-Buffering stop proxies (nginx) from buffering the stream.
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@router.get("/health", summary="Liveness probe")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get(
    "/health/ready",
    response_model=ReadinessResponse,
    summary="Readiness probe (database and queue reachable)",
    responses={503: {"model": ReadinessResponse}},
)
def ready(request: Request) -> JSONResponse:
    checks: dict[str, str] = {}
    for name, check in (
        ("database", request.app.state.db.ping),
        ("queue", request.app.state.queue.ping),
    ):
        try:
            check()
            checks[name] = "ok"
        except Exception:
            logger.exception("Readiness check failed", extra={"check": name})
            checks[name] = "unavailable"

    healthy = all(value == "ok" for value in checks.values())
    body = ReadinessResponse(status="ok" if healthy else "unavailable", checks=checks)
    return JSONResponse(body.model_dump(), status_code=200 if healthy else 503)
