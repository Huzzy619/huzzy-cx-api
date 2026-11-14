"""Liveness and readiness probes for Kubernetes."""

from __future__ import annotations

from django.db import connection
from django.http import HttpRequest, HttpResponse, JsonResponse


def healthz(_request: HttpRequest) -> HttpResponse:
    """Liveness: process is up. Does not touch the database."""
    return JsonResponse({"status": "ok"})


def readyz(_request: HttpRequest) -> HttpResponse:
    """Readiness: database is reachable."""
    try:
        connection.ensure_connection()
    except Exception as exc:  # noqa: BLE001 — probe must return 503 on any DB failure
        return JsonResponse({"status": "unavailable", "detail": str(exc)}, status=503)
    return JsonResponse({"status": "ok"})
