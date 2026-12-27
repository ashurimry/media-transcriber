"""HTTP middleware: request ids + access logging, and an early request-size guard."""

import logging
import time
import uuid

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.logging_config import log_context

logger = logging.getLogger("app.access")

REQUEST_ID_HEADER = "X-Request-ID"
_MAX_REQUEST_ID_LENGTH = 64


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Assigns a request id (honouring an incoming one), logs one line per request."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        incoming = request.headers.get(REQUEST_ID_HEADER, "")
        request_id = (
            incoming[:_MAX_REQUEST_ID_LENGTH]
            if incoming.isprintable() and incoming
            else uuid.uuid4().hex
        )
        request.state.request_id = request_id

        with log_context(request_id=request_id):
            started = time.perf_counter()
            response = await call_next(request)
            duration_ms = round((time.perf_counter() - started) * 1000, 1)
            response.headers[REQUEST_ID_HEADER] = request_id

            # Probes would drown out everything else at INFO.
            level = logging.DEBUG if request.url.path.startswith("/api/health") else logging.INFO
            logger.log(
                level,
                "%s %s -> %s",
                request.method,
                request.url.path,
                response.status_code,
                extra={"duration_ms": duration_ms},
            )
            return response


class MaxBodySizeMiddleware:
    """Rejects oversized requests from the Content-Length header *before* the body is read.

    Starlette spools multipart uploads to disk before a handler runs, so without this a huge
    upload would be fully received first. Requests without Content-Length (chunked) are not
    covered here; in production the reverse proxy should enforce a limit too.
    """

    def __init__(self, app: ASGIApp, max_body_bytes: int) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = dict(scope["headers"])
            raw_length = headers.get(b"content-length")
            if (
                raw_length is not None
                and raw_length.isdigit()
                and int(raw_length) > self.max_body_bytes
            ):
                logger.warning(
                    "Rejected oversized request",
                    extra={"content_length": int(raw_length), "path": scope["path"]},
                )
                response = JSONResponse(
                    status_code=413,
                    content={
                        "error": {
                            "code": "file_too_large",
                            "message": "Request exceeds the maximum upload size.",
                        }
                    },
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
