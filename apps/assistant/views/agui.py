"""``POST /api/v1/assistant/agui``: the Ask Kora agent as an AG-UI endpoint.

Only the CopilotKit runtime in the web app calls it (ASK-AGUI-01, -04). Every
request must carry both:

- ``X-Kora-Runtime-Key``: the shared key that proves the runtime sent it;
- ``Authorization: Bearer <access token>``: the user's own token, forwarded by
  the runtime and checked here again, because the runtime is not trusted to
  authorise.

The rest (thread owner, limits, the run) is ``StartRunService``.
"""

import uuid

from ag_ui.core import RunAgentInput
from ag_ui.encoder import EventEncoder
from django.conf import settings
from django.http import HttpRequest, StreamingHttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from pydantic import ValidationError

from apps.assistant.services.runs.start import StartRunService
from apps.assistant.utils import (
    authenticate_bearer,
    json_error,
    kora_json_error,
    runtime_key_valid,
)
from apps.common.db import release_db_connection
from apps.common.exceptions import KoraError
from apps.common.permissions import Permission


@csrf_exempt
@require_POST
async def agui_view(request: HttpRequest):
    if not settings.ASSISTANT_RUNTIME_KEY:
        return json_error(404, "Ask Kora is not enabled.")

    if not runtime_key_valid(request):
        return json_error(
            403, "This endpoint only accepts calls from the Kora runtime."
        )

    principal = await authenticate_bearer(request)
    if principal is None:
        return json_error(401, "Sign in again.")
    if not principal.has_permission(Permission.ASSISTANT_USE):
        return json_error(403, f"Missing permission: {Permission.ASSISTANT_USE}")

    try:
        run_input = RunAgentInput.model_validate_json(request.body)
        thread_id = uuid.UUID(run_input.thread_id)
    except ValidationError, ValueError:
        return json_error(400, "The request is not a valid AG-UI run.")

    try:
        queue = await StartRunService(
            principal=principal, run_input=run_input, thread_id=thread_id
        ).process()
    except KoraError as error:
        return kora_json_error(error)

    # Imported here: it loads LangChain (apps/common/tests/test_startup_imports.py).
    from apps.assistant.services.runs.run import stream_events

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
