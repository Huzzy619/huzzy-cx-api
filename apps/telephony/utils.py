"""Small helpers for telephony HTTP views."""

from typing import Any
from uuid import UUID

from apps.common.exceptions import PermissionDeniedError
from apps.telephony.services.direct_calls.calls import Caller


def direct_caller(request: Any) -> Caller:
    """The signed-in person. An API key has no voice to call with."""

    auth = request.auth
    if auth.is_service or not auth.user_id:
        raise PermissionDeniedError("Only a signed-in person can place a call.")

    return Caller(
        organisation_id=UUID(str(auth.organisation_id)),
        user_id=UUID(str(auth.user_id)),
        permissions=frozenset(auth.scopes),
    )
