"""Organisation id in the URL must match the caller's organisation."""

from __future__ import annotations

import re

from apps.common.exceptions import NotFoundError

_ORG_PATH = re.compile(
    r"/api/v1/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})(?:/|$)"
)


def path_organisation_id(request) -> str | None:
    match = _ORG_PATH.search(getattr(request, "path", "") or "")
    if match is None:
        return None
    return match.group(1).lower()


def require_path_organisation(request, organisation_id: str | None) -> None:
    """404 when a credential is bound to a different organisation than the path."""

    path_org = path_organisation_id(request)
    if path_org is None or not organisation_id:
        return
    if path_org != str(organisation_id).lower():
        raise NotFoundError("Not found.")


def require_body_matches_path(request, organisation_id) -> None:
    """A worker body cannot name a different organisation than the URL."""

    path_org = path_organisation_id(request)
    if path_org is None or organisation_id is None:
        return
    if path_org != str(organisation_id).lower():
        raise NotFoundError("Not found.")
