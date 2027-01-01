"""Checks that what a workflow points at exists here and would work."""

from uuid import UUID

from apps.actions.models import HighRiskActionDefinition
from apps.actions.services.policy import DEFAULT_MAXIMUM
from apps.contact_centres.models import Queue
from apps.integrations.models import IntegrationSource, ToolDefinition
from apps.voice_agents.models import VoiceAgentVersion
from apps.workflows.services.checks.graph import amount_of, issue


async def reference_issues(*, organisation_id, document: dict) -> list[dict]:
    """Steps whose agent, queue, action or approval policy can't be used.

    A step with the setting left blank is ``issues_for``'s to report.
    """

    issues: list[dict] = []
    for node in _nodes(document):
        check = _CHECKS.get(node["kind"])
        if check:
            found = await check(organisation_id, node)
            if found:
                code, message = found
                issues.append(issue("error", message, node_id=node["id"], code=code))

    return issues


def _nodes(document) -> list[dict]:
    """The steps in a flat shape. Damaged ones are skipped."""

    raw_nodes = document.get("nodes") if isinstance(document, dict) else None
    nodes = []
    for raw in raw_nodes if isinstance(raw_nodes, list) else []:
        data = raw.get("data") if isinstance(raw, dict) else None
        if not isinstance(data, dict):
            continue

        config = data.get("config")
        nodes.append(
            {
                "id": str(raw.get("id") or ""),
                "kind": str(data.get("kind") or ""),
                "label": str(data.get("label") or raw.get("id") or ""),
                "config": config if isinstance(config, dict) else {},
            }
        )

    return nodes


def _setting(node: dict, name: str) -> str:
    return str(node["config"].get(name) or "").strip()


def _uuid(value: str) -> UUID | None:
    try:
        return UUID(value)
    except ValueError:
        return None


async def _agent(organisation_id, node: dict) -> tuple[str, str] | None:
    saved = _setting(node, "agent_version_id")
    if not saved:
        return None

    version = (
        await VoiceAgentVersion.objects.select_related("voice_agent")
        .filter(pk=_uuid(saved), voice_agent__organisation_id=organisation_id)
        .afirst()
    )
    if version is None:
        return (
            "agent_not_found",
            f'The agent in "{node["label"]}" is no longer here. Choose another.',
        )

    if version.status != VoiceAgentVersion.Status.PUBLISHED:
        return (
            "agent_not_published",
            f'{version.voice_agent.name} in "{node["label"]}" isn\'t published yet. '
            "Publish the agent first.",
        )

    return None


async def _queue(organisation_id, node: dict) -> tuple[str, str] | None:
    saved = _setting(node, "queue")
    if not saved:
        return None

    queue = await Queue.objects.filter(
        pk=_uuid(saved), organisation_id=organisation_id
    ).afirst()
    if queue is None:
        return (
            "queue_not_found",
            f'The queue in "{node["label"]}" is no longer here. Choose another.',
        )

    if not queue.is_active:
        # A hand-over would quietly go to another queue instead.
        return (
            "queue_switched_off",
            f'{queue.name} in "{node["label"]}" is switched off. Turn it on or '
            "choose another queue.",
        )

    return None


async def _action(organisation_id, node: dict) -> tuple[str, str] | None:
    name = _setting(node, "operation")
    if not name:
        return None

    if await ToolDefinition.objects.filter(
        organisation_id=organisation_id,
        name=name,
        status=ToolDefinition.Status.ENABLED,
        source__status=IntegrationSource.Status.CONNECTED,
    ).aexists():
        return None

    return (
        "action_unavailable",
        f'What "{node["label"]}" does isn\'t connected or is switched off. Turn it '
        "on in Settings, Integrations, or choose something else.",
    )


async def _approval(organisation_id, node: dict) -> tuple[str, str] | None:
    """Whether an approval step can work with its policy as it is now.

    ``refund`` works without a saved policy because one is created with default
    limits.
    """

    code = _setting(node, "action")
    if not code:
        return None

    policy = await HighRiskActionDefinition.objects.filter(
        organisation_id=organisation_id, code=code
    ).afirst()
    if policy is None and code == "refund":
        # The refund policy is made with its defaults the first time it is used.
        maximum = DEFAULT_MAXIMUM
    elif policy is None or not policy.is_active:
        return (
            "approval_policy_not_found",
            f'There is no approval policy for "{node["label"]}". Choose another.',
        )
    elif not policy.allow_ai_initiation:
        return (
            "approval_policy_people_only",
            f'The approval policy in "{node["label"]}" only lets people ask. Choose '
            "another, or allow AI requests in the policy.",
        )
    else:
        maximum = policy.maximum_amount

    amount = amount_of(node["config"].get("amount"))
    if amount is not None and amount > maximum:
        return (
            "approval_amount_too_high",
            f'The amount in "{node["label"]}" is above the policy\'s limit of '
            f"{maximum:,.2f}.",
        )

    return None


_CHECKS = {
    "agent": _agent,
    "human": _queue,
    "action": _action,
    "approval": _approval,
}
