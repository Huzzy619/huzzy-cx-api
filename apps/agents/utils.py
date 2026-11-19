"""Small helpers for agent HTTP views."""

from typing import Any


def principal_ids(request: Any) -> tuple[str, str]:
    """Return ``(organisation_id, user_id)`` strings from the auth context."""

    return str(request.auth.organisation_id), str(request.auth.user_id)
