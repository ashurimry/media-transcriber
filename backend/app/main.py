"""FastAPI application factory."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.middleware import REQUEST_ID_HEADER, MaxBodySizeMiddleware, RequestContextMiddleware
from app.api.routes import router
from app.config import Settings, get_settings
from app.database import Database
from app.errors import AppError
from app.events import EventPublisher, EventSource, RedisEventPublisher, RedisEventSource
from app.logging_config import configure_logging
from app.services.job_queue import JobQueue, RqJobQueue
from app.services.storage import UploadStorage
from app.services.transcription_service import TranscriptionService

logger = logging.getLogger(__name__)

_HTTP_ERROR_CODES = {
    400: "bad_request",
    404: "not_found",
    405: "method_not_allowed",
}

# Allow for multipart framing overhead on top of the file itself.
_MULTIPART_OVERHEAD_BYTES = 1024 * 1024


def create_app(
    settings: Settings | None = None,
    queue: JobQueue | None = None,
    events: EventPublisher | None = None,
    event_source: EventSource | None = None,
) -> FastAPI:
    """Build the app. Everything that talks to Redis can be injected (used by the tests)."""
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        db = Database(settings.resolved_database_url)
        db.create_all()
        job_queue = queue or RqJobQueue(settings)
        storage = UploadStorage(settings.upload_dir, settings.max_upload_bytes)

        app.state.db = db
        app.state.queue = job_queue
        app.state.default_language = settings.whisper_language.strip().lower() or "auto"
        app.state.event_source = event_source or RedisEventSource(settings.redis_url)
        app.state.service = TranscriptionService(
            db,
            storage,
            job_queue,
            events or RedisEventPublisher(settings.redis_url),
            default_language=app.state.default_language,
        )
        logger.info(
            "API started",
            extra={
                "database": db.engine.url.render_as_string(hide_password=True),
                "data_dir": str(settings.data_dir),
            },
        )
        try:
            yield
        finally:
            db.dispose()
            logger.info("API stopped")

    app = FastAPI(
        title="Media Transcriber",
        description="Upload an audio/video file and get a transcription back.",
        version="0.1.0",
        lifespan=lifespan,
    )

    # The last middleware added is the outermost. Order (outer -> inner): CORS, request
    # context/logging, size guard -- so even rejected requests get CORS + request-id headers.
    app.add_middleware(
        MaxBodySizeMiddleware, max_body_bytes=settings.max_upload_bytes + _MULTIPART_OVERHEAD_BYTES
    )
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=[REQUEST_ID_HEADER, "Content-Disposition"],
    )

    _register_exception_handlers(app)
    app.include_router(router)
    return app


def _error_response(
    request: Request, status_code: int, code: str, message: str, details: list[dict] | None = None
) -> JSONResponse:
    request_id = getattr(request.state, "request_id", None)
    body: dict = {"code": code, "message": message, "request_id": request_id}
    if details:
        body["details"] = details
    headers = {REQUEST_ID_HEADER: request_id} if request_id else None
    return JSONResponse({"error": body}, status_code=status_code, headers=headers)


def _register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        # 4xx are the client's doing; 5xx are ours and deserve a louder log line.
        level = logging.WARNING if exc.status_code < 500 else logging.ERROR
        logger.log(level, "%s: %s", exc.code, exc.message, extra={"status_code": exc.status_code})
        return _error_response(request, exc.status_code, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        details = [
            {"field": ".".join(str(p) for p in err["loc"]), "message": err["msg"]}
            for err in exc.errors()
        ]
        logger.warning("Request validation failed", extra={"details": details})
        return _error_response(request, 422, "validation_error", "Invalid request.", details)

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        """Framework-raised errors (unknown route, wrong method, unreadable body).

        Without this they would use Starlette's own ``{"detail": ...}`` shape, breaking the
        contract that every error is ``{"error": {"code", "message", "request_id"}}``.
        """
        logger.warning(
            "HTTP error %s: %s", exc.status_code, exc.detail, extra={"status_code": exc.status_code}
        )
        if exc.status_code == 400:
            # FastAPI raises this when the multipart body cannot be parsed. The usual causes are
            # an interrupted upload or the server running out of disk space while spooling it.
            message = (
                "The request body could not be read. If you were uploading a file, the upload "
                "may have been interrupted, or the server may be out of disk space."
            )
        else:
            message = str(exc.detail)
        response = _error_response(
            request, exc.status_code, _HTTP_ERROR_CODES.get(exc.status_code, "http_error"), message
        )
        if exc.headers:  # e.g. "Allow" on a 405
            response.headers.update(exc.headers)
        return response

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error", extra={"path": request.url.path})
        return _error_response(request, 500, "internal_error", "Internal server error.")
