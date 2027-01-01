"""Local fixes for tracing instrumentation."""

from functools import wraps

from django.http import HttpResponse
from opentelemetry.instrumentation.django.middleware.otel_middleware import (
    _DjangoMiddleware,
)

# nginx's code for "client closed request": nothing is sent, it only labels traces.
_CLIENT_CLOSED_REQUEST = 499


def close_spans_for_cancelled_requests() -> None:
    """End the request span when Django cancels a request. Idempotent.

    When a client disconnects, Django cancels the request. The middleware in
    opentelemetry-instrumentation-django (0.66b2, the latest release) calls
    ``process_response`` without ``try/finally``, so ``CancelledError`` leaves
    the span open, the context attached and the active-request count raised.
    Garbage collection later closes the span from another request, which logs
    "Failed to detach context". Remove this once upstream handles it.
    """

    if getattr(_DjangoMiddleware.__call__, "_closes_cancelled", False):
        return

    @wraps(_DjangoMiddleware.__call__)
    def __call__(self, request):
        self.process_request(request)

        try:
            response = self.get_response(request)
        except BaseException:
            # Reuse the normal clean-up. The response is discarded.
            self.process_response(request, HttpResponse(status=_CLIENT_CLOSED_REQUEST))
            raise

        return self.process_response(request, response)

    __call__._closes_cancelled = True  # type: ignore[attr-defined]
    _DjangoMiddleware.__call__ = __call__  # type: ignore[method-assign]
