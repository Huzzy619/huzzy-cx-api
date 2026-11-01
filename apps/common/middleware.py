"""Request correlation id.

Reads ``X-Correlation-Id`` or mints ``corr_{uuid}``, stores it on the request
and a context variable, and echoes it on the response.
"""

from __future__ import annotations

import uuid
from contextvars import ContextVar

correlation_id_var: ContextVar[str] = ContextVar("correlation_id", default="")


def current_correlation_id() -> str:
    return correlation_id_var.get()


class CorrelationIdMiddleware:
    header_name = "X-Correlation-Id"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        incoming = request.headers.get(self.header_name, "").strip()
        correlation_id = incoming or f"corr_{uuid.uuid4().hex}"
        request.correlation_id = correlation_id
        token = correlation_id_var.set(correlation_id)
        try:
            response = self.get_response(request)
        finally:
            correlation_id_var.reset(token)
        response[self.header_name] = correlation_id
        return response
