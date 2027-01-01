"""Worker tool proxy. The worker never receives a tenant URL or secret."""

from ninja import Router

from apps.integrations.schemas import (
    ExecuteInput,
    ExecuteOutput,
    VerifyIdentityInput,
    VerifyIdentityOutput,
)
from apps.integrations.services.tools.worker_proxy import (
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
    """Run a tool in a customer's own system for a live call.

    Secrets stay on the server and never reach the worker.

    Used by: nothing in this repository now. The voice worker runs tools through
    ``/internal/voice/tools/run``.
    """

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
    """Check the caller's identity through a customer's own system, before private
    details are shared.

    Used by: nothing in this repository now. The voice worker uses
    ``/internal/voice/tools/verify-identity``.
    """

    return await WorkerVerifyIdentityService(
        session_id=getattr(request.auth, "session_id", None),
        organisation_id=principal_organisation_id(request.auth),
        interaction_id=payload.interaction_id,
        action=payload.action,
        code=payload.code,
    ).process()
