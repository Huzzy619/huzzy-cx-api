"""Worker tool proxy. The worker never receives a tenant URL or secret."""

from uuid import UUID

from ninja import Router

from apps.common.exceptions import PermissionDeniedError, ValidationError
from apps.integrations.schemas import (
    ExecuteInput,
    ExecuteOutput,
    VerifyIdentityInput,
    VerifyIdentityOutput,
)
from apps.integrations.services.execute import execute_tool
from apps.integrations.services.identity import check_challenge, send_challenge
from apps.interactions.permissions import TemporalWorkerAuth
from apps.voice_agents.models import VoiceSession
from apps.voice_agents.permissions import VoiceWorkerAuth

# A voice session's token, or the Temporal worker driving a digital channel.
router = Router(tags=["internal-tools"], auth=[VoiceWorkerAuth(), TemporalWorkerAuth()])


async def _require_own_interaction(principal, interaction_id) -> None:
    """A voice credential reaches only the call it was issued for."""

    session_id = getattr(principal, "session_id", None)
    if session_id is None:
        return
    if not await VoiceSession.objects.filter(
        pk=session_id, interaction_id=interaction_id
    ).aexists():
        raise PermissionDeniedError("Credential is not bound to this interaction.")


def _organisation_id(principal) -> UUID | None:
    if not getattr(principal, "organisation_id", None):
        return None
    return UUID(str(principal.organisation_id))


@router.post("/execute", response=ExecuteOutput)
async def post_execute(request, payload: ExecuteInput):
    await _require_own_interaction(request.auth, payload.interaction_id)
    result = await execute_tool(
        organisation_id=_organisation_id(request.auth),
        interaction_id=payload.interaction_id,
        tool_name=payload.tool_name,
        parameters=payload.parameters,
        idempotency_key=payload.idempotency_key,
        user_id=None,
        is_service=True,
    )
    return ExecuteOutput(
        status=result.status,
        structured_result=result.structured_result,
        speech_hint=result.speech_hint,
    )


@router.post("/verify_identity", response=VerifyIdentityOutput)
async def post_verify_identity(request, payload: VerifyIdentityInput):
    await _require_own_interaction(request.auth, payload.interaction_id)
    organisation_id = _organisation_id(request.auth)
    if payload.action not in {"send", "check"}:
        raise ValidationError("Verification action must be send or check.")
    if payload.action == "send":
        challenge = await send_challenge(
            organisation_id=organisation_id,
            interaction_id=payload.interaction_id,
        )
        return VerifyIdentityOutput(
            challenge_id=challenge.id,
            status=challenge.status,
            customer_verified=False,
        )
    checked = await check_challenge(
        organisation_id=organisation_id,
        interaction_id=payload.interaction_id,
        code=payload.code,
    )
    return VerifyIdentityOutput(
        challenge_id=checked["challenge_id"],
        status=checked["status"],
        customer_verified=checked["customer_verified"],
    )
