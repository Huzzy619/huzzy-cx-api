"""Request correlation id middleware.

The middleware is async-capable: under ASGI Django calls it as a coroutine, so
a request reaches an async view without a thread hop. It also keeps working in
a sync (WSGI/test client) stack. CORS is handled by ``django-cors-headers``.
"""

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
