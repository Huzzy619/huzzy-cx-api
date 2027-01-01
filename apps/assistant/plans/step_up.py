"""The user confirms it's them before approving a plan with a high-risk step
(ASK-PLAN-24, ASK-MOB-BE-03).

On the web they type their password again. On the phone they spend an M10
step-up token (biometric or device passcode), bound to their device session.
Either way the server records a short-lived proof for this user and plan,
which approval spends.
"""

from apps.actions.utils import DecisionClient
from apps.common.cache import cache
from apps.common.exceptions import KoraError, PermissionDeniedError, ValidationError
from apps.identity.services.factors.step_up import use_step_up

PROOF_SECONDS = 300


class StepUpRequired(KoraError):
    """Approval needs the user to confirm it's them first."""

    code = "step_up_required"
    http_status = 403


def _key(user_id, plan_id) -> str:
    return f"assistant:step-up:{user_id}:{plan_id}"


async def confirm(plan_id, client: DecisionClient, *, password: str = "") -> str:
    """Check the proof and record it. Returns the method used."""

    from apps.identity.models import User

    if client.is_mobile:
        step_up = await use_step_up(
            client.step_up_token,
            user_id=client.user_id,
            organisation_id=client.organisation_id,
            device_session_id=client.device_session_id,
            decision="approve",
        )
        method = step_up.method
    else:
        if not password:
            raise ValidationError("Enter your password to confirm it's you.")

        user = await User.objects.filter(pk=client.user_id, is_active=True).afirst()
        if user is None or not await user.acheck_password(password):
            raise PermissionDeniedError("That password isn't right.")

        method = "password"

    await cache.aset(_key(client.user_id, plan_id), method, timeout=PROOF_SECONDS)
    return method


async def require(plan_id, user_id) -> str:
    """The method the user confirmed with. Raises StepUpRequired."""

    method = await cache.aget(_key(user_id, plan_id))
    if not method:
        raise StepUpRequired("Confirm it's you to approve this plan.")

    return str(method)


async def spend(plan_id, user_id) -> None:
    await cache.adelete(_key(user_id, plan_id))
