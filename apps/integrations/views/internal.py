"""Worker tool proxy. The worker never receives a tenant URL or secret."""

from ninja import Router

from apps.integrations.schemas import (
    ExecuteInput,
    ExecuteOutput,
    VerifyIdentityInput,
    VerifyIdentityOutput,
)
from apps.integrations.services.internal_tools import (
    WorkerExecuteToolService,
    WorkerVerifyIdentityService,
)
from apps.integrations.utils import principal_organisation_id
from apps.interactions.permissions import TemporalWorkerAuth
from apps.voice_agents.permissions import VoiceWorkerAuth

# A voice session's token, or the Temporal worker driving a digital channel.
router = Router(tags=["internal-tools"], auth=[VoiceWorkerAuth(), TemporalWorkerAuth()])


@router.post("/execute", response=ExecuteOutput)
async def post_execute(request, payload: ExecuteInput):
    return await WorkerExecuteToolService(
        session_id=getattr(request.auth, "session_id", None),
        organisation_id=principal_organisation_id(request.auth),
        interaction_id=payload.interaction_id,
        tool_name=payload.tool_name,
        parameters=payload.parameters,
        idempotency_key=payload.idempotency_key,
    ).process()


@router.post("/verify_identity", response=VerifyIdentityOutput)
async def post_verify_identity(request, payload: VerifyIdentityInput):
    return await WorkerVerifyIdentityService(
        session_id=getattr(request.auth, "session_id", None),
        organisation_id=principal_organisation_id(request.auth),
        interaction_id=payload.interaction_id,
        action=payload.action,
        code=payload.code,
    ).process()
