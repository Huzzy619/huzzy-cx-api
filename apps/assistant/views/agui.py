"""``POST /api/v1/assistant/agui``: the Ask Kora agent as an AG-UI endpoint.

Only the CopilotKit runtime in the web app calls it (ASK-AGUI-01, -04). Every
request must carry both:

- ``X-Kora-Runtime-Key``: the shared key that proves the runtime sent it;
- ``Authorization: Bearer <access token>``: the user's own token, forwarded by
  the runtime and checked here again, because the runtime is not trusted to
  authorise.

The run itself is a detached task that writes events to a queue, and the
response streams the queue. When the client disconnects, Django cancels the
response, but the task finishes the run and its result lands in the
checkpoint, so the client can reload it (ASK-AGUI-43).
"""

import asyncio
import hmac
import logging
from collections.abc import AsyncIterator

from ag_ui.core import EventType, RunAgentInput, RunErrorEvent
from ag_ui.encoder import EventEncoder
from django.conf import settings
from django.core.cache import cache
from django.http import HttpRequest, JsonResponse, StreamingHttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from pydantic import ValidationError

from apps.common.permissions import Permission
from apps.common.security import SecurityContext, resolve_security_context_from_token
from apps.identity.tokens import TokenError

logger = logging.getLogger(__name__)

RUNTIME_KEY_HEADER = "HTTP_X_KORA_RUNTIME_KEY"
# A run that takes longer than this is stopped (ASK-AGUI-43).
RUN_TIMEOUT_SECONDS = 120
# Until AK01's AssistantThread table, the first user of a thread id owns it.
_THREAD_OWNER_TTL = 60 * 60 * 24 * 30

# Detached runs are kept here so they are not garbage-collected mid-run.
_detached_runs: set[asyncio.Task] = set()


def _error(status: int, detail: str) -> JsonResponse:
    return JsonResponse({"detail": detail}, status=status)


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


async def _claim_thread(thread_id: str, context: SecurityContext) -> bool:
    """True when the thread is new or already belongs to this user."""

    owner = f"{context.organisation_id}:{context.user_id}"
    key = f"assistant:thread-owner:{thread_id}"
    await cache.aadd(key, owner, timeout=_THREAD_OWNER_TTL)
    return await cache.aget(key) == owner


def _start_detached_run(run_input: RunAgentInput, agent) -> asyncio.Queue:
    """Run the agent in its own task and return the queue of its events.

    ``None`` on the queue marks the end of the run.
    """

    queue: asyncio.Queue = asyncio.Queue()

    async def run() -> None:
        try:
            async with asyncio.timeout(RUN_TIMEOUT_SECONDS):
                async for event in agent.run(run_input):
                    queue.put_nowait(event)
        except Exception:
            logger.exception(
                "Ask Kora run failed", extra={"thread": run_input.thread_id}
            )
            queue.put_nowait(
                RunErrorEvent(
                    type=EventType.RUN_ERROR,
                    message="Ask Kora could not finish this answer.",
                    code="ASSISTANT_RUN_FAILED",
                )
            )
        finally:
            queue.put_nowait(None)

    task = asyncio.create_task(run())
    _detached_runs.add(task)
    task.add_done_callback(_detached_runs.discard)
    return queue


async def _stream(queue: asyncio.Queue, encoder: EventEncoder) -> AsyncIterator[bytes]:
    while (event := await queue.get()) is not None:
        yield encoder.encode(event).encode()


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
    except ValidationError:
        return _error(400, "The request is not a valid AG-UI run.")
    if not await _claim_thread(run_input.thread_id, context):
        return _error(403, "This conversation belongs to someone else.")

    # Imported here: the agent loads LangChain, which the API must not load
    # at startup (apps/common/tests/test_startup_imports.py).
    from apps.assistant.agent import get_agent

    encoder = EventEncoder(accept=request.headers.get("Accept") or "")
    agent = (await get_agent()).clone()
    queue = _start_detached_run(run_input, agent)
    response = StreamingHttpResponse(
        _stream(queue, encoder), content_type=encoder.get_content_type()
    )
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response
