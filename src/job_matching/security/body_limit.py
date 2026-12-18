"""ASGI request-body guard that stops oversized multipart streams early."""

from __future__ import annotations

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send


class RequestBodyLimitMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        upload_max_bytes: int,
        multipart_overhead_bytes: int = 64 * 1024,
    ) -> None:
        self.app = app
        self.limit = upload_max_bytes + multipart_overhead_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope.get("method") != "POST"
            or scope.get("path") != "/api/v1/candidate-ingestions"
        ):
            await self.app(scope, receive, send)
            return
        content_length = Headers(scope=scope).get("content-length")
        if (
            content_length
            and content_length.isdigit()
            and int(content_length) > self.limit
        ):
            await self._reject(scope, receive, send)
            return
        consumed = 0

        async def bounded_receive() -> Message:
            nonlocal consumed
            message = await receive()
            if message["type"] == "http.request":
                consumed += len(message.get("body", b""))
                if consumed > self.limit:
                    raise _BodyLimitExceeded
            return message

        try:
            await self.app(scope, bounded_receive, send)
        except _BodyLimitExceeded:
            await self._reject(scope, receive, send)

    async def _reject(self, scope: Scope, receive: Receive, send: Send) -> None:
        response = JSONResponse(
            status_code=413,
            content={
                "error": {
                    "code": "FILE_TOO_LARGE",
                    "message": "The document exceeds the accepted size.",
                    "retryable": False,
                }
            },
        )
        await response(scope, receive, send)


class _BodyLimitExceeded(Exception):
    pass


__all__ = ["RequestBodyLimitMiddleware"]
