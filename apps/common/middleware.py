"""Request correlation id and CORS.

Both middlewares are async-capable: under ASGI Django calls them as
coroutines, so a request reaches an async view without a thread hop. They also
keep working in a sync (WSGI/test client) stack.
"""

from __future__ import annotations

import uuid
from contextvars import ContextVar

from asgiref.sync import iscoroutinefunction, markcoroutinefunction

correlation_id_var: ContextVar[str] = ContextVar("correlation_id", default="")


def current_correlation_id() -> str:
    return correlation_id_var.get()


class _DualModeMiddleware:
    sync_capable = True
    async_capable = True

    def __init__(self, get_response):
        self.get_response = get_response
        self._is_async = iscoroutinefunction(get_response)
        if self._is_async:
            markcoroutinefunction(self)

    def __call__(self, request):
        if self._is_async:
            return self.__acall__(request)
        return self.handle(request, self.get_response)

    async def __acall__(self, request):
        return await self.ahandle(request, self.get_response)

    def handle(self, request, get_response):
        raise NotImplementedError

    async def ahandle(self, request, get_response):
        raise NotImplementedError


class CorrelationIdMiddleware(_DualModeMiddleware):
    """Reads ``X-Correlation-Id`` or mints ``corr_{uuid}``; echoes it back."""

    header_name = "X-Correlation-Id"

    def _begin(self, request):
        incoming = request.headers.get(self.header_name, "").strip()
        correlation_id = incoming or f"corr_{uuid.uuid4().hex}"
        request.correlation_id = correlation_id
        return correlation_id, correlation_id_var.set(correlation_id)

    def handle(self, request, get_response):
        correlation_id, token = self._begin(request)
        try:
            response = get_response(request)
        finally:
            correlation_id_var.reset(token)
        response[self.header_name] = correlation_id
        return response

    async def ahandle(self, request, get_response):
        correlation_id, token = self._begin(request)
        try:
            response = await get_response(request)
        finally:
            correlation_id_var.reset(token)
        response[self.header_name] = correlation_id
        return response


class CorsMiddleware(_DualModeMiddleware):
    """Minimal CORS for the browser console calling the API directly.

    Only origins in ``settings.CORS_ALLOWED_ORIGINS`` are allowed, with
    credentials, so the httpOnly refresh cookie travels on ``/auth/refresh``.
    Preflights are answered here, before authentication.
    """

    allow_methods = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
    allow_headers = "Authorization, Content-Type, X-Correlation-Id, Idempotency-Key"
    expose_headers = "X-Correlation-Id"
    max_age = "600"

    def _preflight(self, request):
        from django.conf import settings
        from django.http import HttpResponse

        origin = request.headers.get("Origin", "")
        allowed = bool(origin) and origin in settings.CORS_ALLOWED_ORIGINS
        is_preflight = (
            request.method == "OPTIONS"
            and "Access-Control-Request-Method" in request.headers
        )
        if not is_preflight:
            return origin, allowed, None
        response = HttpResponse(status=204)
        if allowed:
            response["Access-Control-Allow-Methods"] = self.allow_methods
            response["Access-Control-Allow-Headers"] = self.allow_headers
            response["Access-Control-Max-Age"] = self.max_age
        return origin, allowed, response

    def _decorate(self, response, origin: str, allowed: bool):
        if allowed:
            response["Access-Control-Allow-Origin"] = origin
            response["Access-Control-Allow-Credentials"] = "true"
            response["Access-Control-Expose-Headers"] = self.expose_headers
        response["Vary"] = ", ".join(
            filter(None, [response.get("Vary", ""), "Origin"])
        )
        return response

    def handle(self, request, get_response):
        origin, allowed, response = self._preflight(request)
        if response is None:
            response = get_response(request)
        return self._decorate(response, origin, allowed)

    async def ahandle(self, request, get_response):
        origin, allowed, response = self._preflight(request)
        if response is None:
            response = await get_response(request)
        return self._decorate(response, origin, allowed)
