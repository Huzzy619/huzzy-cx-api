"""Service token for the Temporal worker. It is not a user credential."""

from __future__ import annotations

import hmac

from django.conf import settings

from apps.common.security import AsyncHttpBearer


class TemporalWorkerAuth(AsyncHttpBearer):
    async def authenticate(self, request, token):  # noqa: ARG002
        expected = str(getattr(settings, "TEMPORAL_WORKER_TOKEN", "") or "")
        if not expected or not token or len(token) != len(expected):
            return None
        if not hmac.compare_digest(token, expected):
            return None
        return {"worker": "temporal"}
