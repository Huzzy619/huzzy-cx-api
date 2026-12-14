"""Task queues and workflow ids. The sprint file is the catalog.

Queues with no workflow yet still get a worker so the plane is up.
Post-call ids are ``postcall:{interaction_id}`` on ``kora.ai``.
"""

HEALTH_QUEUE = "kora.health"
AI_QUEUE = "kora.ai"
WORKFLOWS_QUEUE = "kora.workflows"
CAMPAIGNS_QUEUE = "kora.campaigns"
ACTIONS_QUEUE = "kora.actions"
JOBS_QUEUE = "kora.jobs"
ASSISTANT_QUEUE = "kora.assistant"

PLANE_QUEUES = (
    HEALTH_QUEUE,
    AI_QUEUE,
    WORKFLOWS_QUEUE,
    CAMPAIGNS_QUEUE,
    ACTIONS_QUEUE,
    JOBS_QUEUE,
    ASSISTANT_QUEUE,
)

IDLE_QUEUES = (CAMPAIGNS_QUEUE,)


def postcall_workflow_id(interaction_id: str) -> str:
    return f"postcall:{interaction_id}"
