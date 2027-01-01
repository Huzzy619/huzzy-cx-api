"""Worker tool proxy services. The worker never receives a tenant URL or secret."""

from typing import Any
from uuid import UUID

from apps.common.base_service import BaseService
from apps.common.exceptions import PermissionDeniedError, ValidationError
from apps.integrations.schemas import ExecuteOutput, VerifyIdentityOutput
from apps.integrations.services.security.caller_codes import (
    check_challenge,
    send_challenge,
)
from apps.integrations.services.tools.execute import execute_tool
from apps.voice_agents.repositories.voice_agent import voice_session_repository


async def require_own_interaction(*, session_id, interaction_id) -> None:
    """A voice credential reaches only the call it was issued for.

    ``session_id`` is ``None`` for the Temporal worker, which may reach any.
    """

    if session_id is None:
        return
    if not await voice_session_repository.abound_to_interaction(
        session_id=session_id, interaction_id=interaction_id
    ):
        raise PermissionDeniedError("Credential is not bound to this interaction.")


class WorkerExecuteToolService(BaseService):
    def __init__(
        self,
        *,
        session_id,
        organisation_id: UUID | None,
        interaction_id: UUID,
        tool_name: str,
        parameters: dict,
        idempotency_key,
    ):
        self.session_id = session_id
        self.organisation_id = organisation_id
        self.interaction_id = interaction_id
        self.tool_name = tool_name
        self.parameters = parameters
        self.idempotency_key = idempotency_key

    async def process(self, *args: Any, **kwargs: Any) -> ExecuteOutput:
        await require_own_interaction(
            session_id=self.session_id, interaction_id=self.interaction_id
        )

        result = await execute_tool(
            organisation_id=self.organisation_id,
            interaction_id=self.interaction_id,
            tool_name=self.tool_name,
            parameters=self.parameters,
            idempotency_key=self.idempotency_key,
            user_id=None,
            is_service=True,
        )
        return ExecuteOutput(
            status=result.status,
            structured_result=result.structured_result,
            speech_hint=result.speech_hint,
        )


class WorkerVerifyIdentityService(BaseService):
    def __init__(
        self,
        *,
        session_id,
        organisation_id: UUID | None,
        interaction_id: UUID,
        action: str,
        code: str,
    ):
        self.session_id = session_id
        self.organisation_id = organisation_id
        self.interaction_id = interaction_id
        self.action = action
        self.code = code

    async def process(self, *args: Any, **kwargs: Any) -> VerifyIdentityOutput:
        await require_own_interaction(
            session_id=self.session_id, interaction_id=self.interaction_id
        )

        if self.action not in {"send", "check"}:
            raise ValidationError("Verification action must be send or check.")

        if self.action == "send":
            challenge = await send_challenge(
                organisation_id=self.organisation_id,
                interaction_id=self.interaction_id,
            )
            return VerifyIdentityOutput(
                challenge_id=challenge.id,
                status=challenge.status,
                customer_verified=False,
            )

        checked = await check_challenge(
            organisation_id=self.organisation_id,
            interaction_id=self.interaction_id,
            code=self.code,
        )

        return VerifyIdentityOutput(
            challenge_id=checked["challenge_id"],
            status=checked["status"],
            customer_verified=checked["customer_verified"],
        )
