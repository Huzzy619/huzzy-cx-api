"""``POST /api/v1/assistant/agui``: the Ask Kora agent as an AG-UI endpoint.

Only the CopilotKit runtime in the web app calls it (ASK-AGUI-01, -04). Every
request must carry both:

- ``X-Kora-Runtime-Key``: the shared key that proves the runtime sent it;
- ``Authorization: Bearer <access token>``: the user's own token, forwarded by
  the runtime and checked here again, because the runtime is not trusted to
  authorise.

Then, in order: the ``assistant:use`` permission, a valid run, the thread's
owner, message rate limits, this process's run limit, and one run per thread.
The run itself happens in ``apps.assistant.runs``.
"""

import hmac
import uuid

from ag_ui.core import RunAgentInput
from ag_ui.encoder import EventEncoder
from django.conf import settings
from django.http import HttpRequest, JsonResponse, StreamingHttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from pydantic import ValidationError

from apps.assistant import limits, metering
from apps.assistant.models import AssistantRun, AssistantThread
from apps.assistant.run_context import RunContext
from apps.common.db import release_db_connection
from apps.common.permissions import Permission
from apps.common.security import SecurityContext, resolve_security_context_from_token
from apps.identity.tokens import TokenError
from apps.organisations.models import Organisation

RUNTIME_KEY_HEADER = "HTTP_X_KORA_RUNTIME_KEY"
# Seconds a client should wait when this process is at its run limit.
BUSY_RETRY_AFTER = 5


def _error(status: int, detail: str, retry_after: int | None = None) -> JsonResponse:
    response = JsonResponse({"detail": detail}, status=status)
    if retry_after is not None:
        response["Retry-After"] = str(retry_after)
    return response


def _runtime_key_valid(request: HttpRequest) -> bool:
    expected = settings.ASSISTANT_RUNTIME_KEY
    given = request.META.get(RUNTIME_KEY_HEADER, "")
    return bool(expected) and hmac.compare_digest(given.encode(), expected.encode())


async def _authenticate(request: HttpRequest) -> SecurityContext | None:
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None
    try:
        context = await resolve_security_context_from_token(
            token=token.strip(), allow_api_keys=False
        )
    except TokenError:
        return None
    # A human user only: service accounts do not chat.
    return context if context.user_id and not context.is_service else None


async def _own_thread(
    thread_id: uuid.UUID, context: SecurityContext
) -> AssistantThread | None:
    """The thread, created on first use; ``None`` when it is someone else's."""

    thread, _ = await AssistantThread.super_objects.aget_or_create(
        id=thread_id,
        defaults={
            "organisation_id": context.organisation_id,
            "user_id": context.user_id,
        },
    )
    mine = str(thread.organisation_id) == str(context.organisation_id) and str(
        thread.user_id
    ) == str(context.user_id)
    return thread if mine else None


def _sends_new_message(run_input: RunAgentInput) -> bool:
    """True when the run carries a new user message, not a resume or the
    result of a frontend tool."""

    forwarded = run_input.forwarded_props or {}
    if isinstance(forwarded, dict) and (forwarded.get("command") or {}).get("resume"):
        return False
    return bool(run_input.messages) and run_input.messages[-1].role == "user"


async def _run_context(context: SecurityContext) -> RunContext:
    organisation = await Organisation.objects.aget(id=context.organisation_id)
    return RunContext(
        principal=context,
        organisation_name=organisation.name,
        timezone=organisation.timezone,
        degraded=await metering.over_daily_cap(context.organisation_id),
    )


@csrf_exempt
@require_POST
async def agui_view(request: HttpRequest):
    if not settings.ASSISTANT_RUNTIME_KEY:
        return _error(404, "Ask Kora is not enabled.")
    if not _runtime_key_valid(request):
        return _error(403, "This endpoint only accepts calls from the Kora runtime.")
    context = await _authenticate(request)
    if context is None:
        return _error(401, "Sign in again.")
    if not context.has_permission(Permission.ASSISTANT_USE):
        return _error(403, f"Missing permission: {Permission.ASSISTANT_USE}")
    try:
        run_input = RunAgentInput.model_validate_json(request.body)
        thread_id = uuid.UUID(run_input.thread_id)
    except ValidationError, ValueError:
        return _error(400, "The request is not a valid AG-UI run.")
    thread = await _own_thread(thread_id, context)
    if thread is None:
        return _error(403, "This conversation belongs to someone else.")
    if _sends_new_message(run_input):
        hit = await limits.count_message(str(context.user_id), context.organisation_id)
        if hit is not None:
            return _error(429, hit.detail, retry_after=hit.retry_after)

    # Imported here: the agent loads LangChain, which the API must not load
    # at startup (apps/common/tests/test_startup_imports.py).
    from apps.assistant.agent import get_agent
    from apps.assistant.runs import Run, active_runs, start_run, stream_events

    if len(active_runs) >= settings.ASSISTANT_MAX_CONCURRENT_RUNS:
        return _error(429, "Ask Kora is busy. Try again in a moment.", BUSY_RETRY_AFTER)
    run_id = uuid.uuid4()
    if not await limits.claim_thread_run(str(thread.id), str(run_id)):
        return _error(409, "Ask Kora is still answering in this conversation.")

    try:
        run_context = await _run_context(context)
        record = await AssistantRun.objects.acreate(
            id=run_id,
            organisation_id=context.organisation_id,
            user_id=context.user_id,
            thread=thread,
            degraded=run_context.degraded,
        )
    except Exception:
        await limits.release_thread_run(str(thread.id), str(run_id))
        raise

    agent = (await get_agent()).clone()
    queue = start_run(
        Run(
            run_input=run_input,
            agent=agent,
            thread=thread,
            record=record,
            context=run_context,
        )
    )
    encoder = EventEncoder(accept=request.headers.get("Accept") or "")
    # The response streams for as long as the run lasts; don't hold a pooled
    # connection for all of it.
    await release_db_connection()
    response = StreamingHttpResponse(
        stream_events(queue, encoder.encode), content_type=encoder.get_content_type()
    )
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response
