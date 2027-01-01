"""Step-up tokens for decisions made on a phone (M10, MOB-BE-14).

Before a phone approves a high-risk action it proves the person is holding it:
the app runs Face ID / fingerprint (or the device passcode) and then asks for a
step-up token. The token is:

- short-lived (``STEP_UP_SECONDS``) and single use;
- bound to the user, organisation and phone (device session) that asked;
- scoped to one kind of decision.

Two scopes exist. ``approval.decide`` (approve or reject) needs a biometric or
the device passcode. ``approval.reject`` is what Reject on a notification gets:
the OS only runs that action on an unlocked phone, so the unlock is the proof.
That trade-off is deliberate: a reject can never move money.

The server cannot see the biometric itself (device-key signatures are v1.1), so
the token records the person's intent and the method for the audit.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass

from apps.common.cache import cache
from apps.common.exceptions import PermissionDeniedError, ValidationError


class StepUpRequiredError(PermissionDeniedError):
    """The phone must confirm it's the person (again). The app re-prompts."""

    code = "step_up_required"


STEP_UP_SECONDS = 5 * 60

DECIDE = "approval.decide"
REJECT_ONLY = "approval.reject"

BIOMETRIC = "biometric"
DEVICE_PASSCODE = "device_passcode"
DEVICE_UNLOCK = "device_unlock"

# Which proofs each scope accepts.
METHODS_FOR_SCOPE = {
    DECIDE: {BIOMETRIC, DEVICE_PASSCODE},
    REJECT_ONLY: {BIOMETRIC, DEVICE_PASSCODE, DEVICE_UNLOCK},
}
# Which scopes allow each decision.
SCOPES_FOR_DECISION = {
    "approve": {DECIDE},
    "reject": {DECIDE, REJECT_ONLY},
}


@dataclass(frozen=True)
class StepUp:
    method: str
    scope: str
    device_session_id: str


def _key(token: str) -> str:
    return "stepup:" + hashlib.sha256(token.encode()).hexdigest()


async def issue_step_up(
    *, user_id, organisation_id, device_session_id, method: str, scope: str
) -> tuple[str, int]:
    """Returns ``(token, expires_in_seconds)``."""

    if not device_session_id:
        raise ValidationError("Step-up is only for the Kora phone app.")
    if method not in METHODS_FOR_SCOPE.get(scope, set()):
        raise ValidationError("This step-up method isn't allowed for that action.")

    token = secrets.token_urlsafe(32)
    await cache.aset(
        _key(token),
        {
            "user_id": str(user_id),
            "organisation_id": str(organisation_id),
            "device_session_id": str(device_session_id),
            "method": method,
            "scope": scope,
        },
        timeout=STEP_UP_SECONDS,
    )

    return token, STEP_UP_SECONDS


async def use_step_up(
    token: str | None, *, user_id, organisation_id, device_session_id, decision: str
) -> StepUp:
    """Check and spend a token. Anything wrong is a 403 with a plain reason."""

    if not token:
        raise StepUpRequiredError("Confirm it's you on this phone first.")

    key = _key(token)
    stored = await cache.aget(key)
    # Delete first: only the caller that removes the key may use it.
    if not stored or not await cache.adelete(key):
        raise StepUpRequiredError("That confirmation expired. Confirm it's you again.")

    if (
        stored["user_id"] != str(user_id)
        or stored["organisation_id"] != str(organisation_id)
        or stored["device_session_id"] != str(device_session_id)
    ):
        raise StepUpRequiredError("That confirmation was for another session.")

    if stored["scope"] not in SCOPES_FOR_DECISION[decision]:
        raise StepUpRequiredError("That confirmation doesn't allow this decision.")

    return StepUp(
        method=stored["method"],
        scope=stored["scope"],
        device_session_id=stored["device_session_id"],
    )
