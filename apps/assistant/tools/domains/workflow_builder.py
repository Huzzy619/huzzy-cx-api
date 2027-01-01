"""Kora builds and changes workflows as drafts (AK13).

The model describes a workflow as steps (``key``, ``kind``, ``label``,
``config``), each naming the step each of its outcomes goes to (``next``,
``when_done``, ``when_fallback``…). Kora turns those into the labelled links
the designer needs, lays the steps out on the canvas, checks
them with the same rules as the designer, and adds them to the draft one at a
time while the user watches. Neither tool publishes: a person publishes from
the workflow designer.
"""

from typing import Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from apps.assistant.plans.references import pending_step
from apps.assistant.services.changes import building
from apps.assistant.tools import effects
from apps.assistant.tools.domains.studio_write import agent_for, blocked_by, observe
from apps.assistant.tools.registry import register_write_tool
from apps.assistant.tools.spec import Preview, StepBlocked, ToolContext, WriteContract
from apps.common.exceptions import KoraError
from apps.common.permissions import Permission
from apps.voice_agents.services.studio import drafts as studio
from apps.workflows.services import publish
from apps.workflows.services.checks.graph import CONFIG_KEYS, blocking, issues_for

StepKind = Literal[
    "trigger",
    "agent",
    "condition",
    "action",
    "human",
    "timer",
    "approval",
    "jev",
    "end",
]

# Where each outcome of a step goes: the field the model fills, and the label
# the designer needs on that link. Steps of other kinds go on with ``next``.
OUTCOMES: dict[str, dict[str, str]] = {
    "agent": {
        "when_done": "end_interaction",
        "when_handoff": "handoff",
        "when_fallback": "fallback",
    },
    "jev": {
        "when_done": "continue",
        "when_handoff": "handoff",
        "when_fallback": "fallback",
    },
    "condition": {"when_true": "true", "when_false": "false"},
    "approval": {"next": "", "when_rejected": "rejected"},
    "end": {},
}
PLAIN = {"next": ""}
OUTCOME_FIELDS = (
    "next",
    "when_done",
    "when_handoff",
    "when_fallback",
    "when_true",
    "when_false",
    "when_rejected",
)

STEP_GUIDE = (
    "Each step names the key of the step each outcome goes to. Kinds, their "
    "config (all values are strings) and outcomes: "
    "trigger {event: inbound.voice | campaign.dial | interaction.completed} "
    "→ next; "
    "agent {channel: voice | digital} with voice_agent_id → when_done (the "
    "call ended normally), when_handoff (asked for a person), when_fallback "
    "(required: it couldn't finish); "
    "condition {expression, e.g. state.verified == true} → when_true, "
    "when_false; "
    "jev {prompt} → when_done, when_handoff, when_fallback; "
    "approval {action, amount} → next, when_rejected; "
    "human {queue: a queue id from list_queues}, "
    "timer {seconds}, action {operation} → next; "
    "end {outcome: resolved | escalated | abandoned | failed} has no outcomes. "
    "Exactly one trigger, at least one end, no loops."
)


def outcomes_for(kind: str) -> dict[str, str]:
    return OUTCOMES.get(kind, PLAIN)


# Stands in for an agent version until the agent step has run.
PENDING_VERSION = "pending"


class WorkflowStep(BaseModel):
    key: str = Field(
        pattern=r"^[a-z][a-z0-9_]{0,39}$",
        description="A short unique name such as verify_caller. Links use it.",
    )
    kind: StepKind
    label: str = Field(
        min_length=1,
        max_length=40,
        description="A few words shown on the canvas, such as 'Ada takes the call'.",
    )
    config: dict[str, str] = Field(default_factory=dict)
    voice_agent_id: UUID | None = Field(
        None,
        description=(
            "Agent steps only: the AI agent that talks, from list_voice_agents "
            "or '$step:N.voice_agent_id'."
        ),
    )
    next: str | None = Field(None, description="The step after this one.")
    when_done: str | None = Field(None, description="Agent or jev: ended normally.")
    when_handoff: str | None = Field(None, description="Agent or jev: wants a person.")
    when_fallback: str | None = Field(
        None, description="Agent or jev: couldn't finish. Required for an agent."
    )
    when_true: str | None = Field(None, description="Condition: it holds.")
    when_false: str | None = Field(None, description="Condition: it doesn't.")
    when_rejected: str | None = Field(None, description="Approval: turned down.")

    @field_validator("config", mode="before")
    @classmethod
    def _queue_by_either_name(cls, config: Any) -> Any:
        """Other tools call it ``queue_id``. Taking both saves sending a whole
        workflow again over one name."""

        if isinstance(config, dict) and "queue_id" in config and "queue" not in config:
            config = dict(config)
            config["queue"] = config.pop("queue_id")
        return config

    def outcomes(self) -> dict[str, str]:
        """The outcomes this step names: field → target key."""

        return {
            field: getattr(self, field)
            for field in OUTCOME_FIELDS
            if getattr(self, field, None)
        }


def links_from(steps: list[WorkflowStep]) -> list[WorkflowLink]:
    return [
        WorkflowLink(
            source=step.key, target=target, label=outcomes_for(step.kind)[field]
        )
        for step in steps
        for field, target in step.outcomes().items()
        if field in outcomes_for(step.kind)
    ]


def outcome_mistakes(step: WorkflowStep, keys: set[str]) -> list[str]:
    """Outcomes this kind of step doesn't have, or that lead nowhere."""

    allowed = outcomes_for(step.kind)
    mistakes = []
    for field, target in step.outcomes().items():
        if field not in allowed:
            others = ", ".join(allowed) or "no outcomes"
            mistakes.append(
                f'A {step.kind} step has {others}, not {field} ("{step.key}").'
            )
        elif target not in keys:
            mistakes.append(
                f'"{step.key}" {field} goes to "{target}", which isn\'t a step.'
            )

    return mistakes


class WorkflowLink(BaseModel):
    source: str = Field(description="The key of the step it leaves.")
    target: str = Field(description="The key of the step it goes to.")
    label: str = Field(
        "", max_length=40, description="Which outcome takes this path, if any."
    )


def document_for(
    steps: list[WorkflowStep],
    links: list[WorkflowLink],
    versions: dict[str, str],
    placed: dict[str, dict] | None = None,
) -> dict:
    """The canvas document. Steps already on the canvas keep their place."""

    placed = placed or {}
    positions = building.layout(
        [step.key for step in steps], [(link.source, link.target) for link in links]
    )

    taken = {
        (raw["position"]["x"], raw["position"]["y"])
        for raw in placed.values()
        if raw.get("position")
    }

    nodes = []
    for step in steps:
        config = dict(step.config)

        if step.kind == "agent":
            config["agent_version_id"] = versions.get(step.key) or config.get(
                "agent_version_id", ""
            )
            config.setdefault("channel", "voice")

        position = placed.get(step.key, {}).get("position")
        if position:
            spot = (position["x"], position["y"])
        else:
            # A new step goes below whatever already sits in its column.
            spot = positions[step.key]
            while spot in taken:
                spot = (spot[0], spot[1] + building.ROW)

            taken.add(spot)

        nodes.append(building.node(step.key, step.kind, step.label, config, spot))

    return {
        "schema_version": 1,
        "nodes": nodes,
        "edges": [
            building.edge(link.source, link.target, link.label) for link in links
        ],
    }


def problems(document: dict) -> list[str]:
    return [item["message"] for item in blocking(issues_for(document))]


def new_problems(before: dict, after: dict) -> list[str]:
    """What a change would break. Problems that were already there don't stop
    it, so a workflow can be put right one step at a time."""

    known = {
        (item.get("code"), item.get("node_id")) for item in blocking(issues_for(before))
    }
    return [
        item["message"]
        for item in blocking(issues_for(after))
        if (item.get("code"), item.get("node_id")) not in known
    ]


def _is_id(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def config_mistakes(step: WorkflowStep) -> list[str]:
    """Config the runtime would ignore, or a hand-over with no queue."""

    found = []
    unknown = sorted(set(step.config) - CONFIG_KEYS.get(step.kind, set()))
    if unknown:
        allowed = ", ".join(sorted(CONFIG_KEYS.get(step.kind, set()))) or "none"
        found.append(
            f'Step "{step.key}" ({step.kind}) has config {", ".join(unknown)}, '
            f"which a {step.kind} step doesn't use. Use only: {allowed}."
        )

    if step.kind == "human" and not _is_id(step.config.get("queue", "")):
        found.append(
            f'Human step "{step.key}" needs config.queue: a queue id from list_queues.'
        )

    return found


def _check(steps: list[WorkflowStep]) -> None:
    """The designer's rules, before anything is proposed."""

    keys = [step.key for step in steps]
    if len(set(keys)) != len(keys):
        raise ValueError("Each step needs its own key.")

    found = []
    for step in steps:
        found += outcome_mistakes(step, set(keys))

        if step.kind == "agent" and not (
            step.voice_agent_id or step.config.get("agent_version_id")
        ):
            found.append(f'Agent step "{step.key}" needs a voice_agent_id.')

        found += config_mistakes(step)

        if step.kind == "agent" and not step.when_fallback:
            found.append(
                f'Agent step "{step.key}" needs when_fallback: the step for when '
                "the agent can't finish, often a person."
            )

    if not found:
        versions = {step.key: PENDING_VERSION for step in steps if step.kind == "agent"}
        found = problems(document_for(steps, links_from(steps), versions))

    if found:
        raise ValueError(" ".join(found[:5]) + f" ({STEP_GUIDE})")


async def agent_versions(ctx: ToolContext, steps: list[WorkflowStep]) -> dict:
    """The agent version each agent step runs: its draft until it is
    published (publishing keeps the same version), else its live one."""

    versions = {}
    for step in steps:
        if step.kind != "agent" or step.voice_agent_id is None:
            continue

        if pending_step(step.voice_agent_id) is not None:
            versions[step.key] = PENDING_VERSION
            continue

        agent = await agent_for(ctx, step.voice_agent_id)
        state = await studio.studio_state(voice_agent=agent)
        version = state["draft"] or state["live"]
        if version is None:
            raise StepBlocked(f"{agent.name} has no settings saved yet.")

        versions[step.key] = str(version.id)

    return versions


async def build_on_canvas(ctx: ToolContext, definition, drafts: list[dict]) -> None:
    link = f"/app/designer/workflows/{definition.id}"
    await building.show_building(
        ctx,
        kind="workflow",
        record_id=str(definition.id),
        label=definition.name,
        link=link,
    )

    for draft in drafts:
        await publish.save_draft(
            organisation_id=ctx.organisation_id,
            definition_id=definition.id,
            document=draft,
        )
        await building.workflow_changed(ctx, definition.id)


def _agents_note(steps: list[WorkflowStep]) -> str:
    if any(step.kind == "agent" for step in steps):
        return " Publish its AI agents before you publish it."
    return ""


# Create ------------------------------------------------------------------------


class CreateWorkflowArgs(BaseModel):
    name: str = Field(min_length=2, max_length=160, title="Name")
    channel_scope: Literal["any", "voice", "digital"] = Field(
        "any", title="Channels", description="Which conversations it runs for."
    )
    steps: list[WorkflowStep] = Field(
        min_length=2, max_length=40, description="In the order they run. " + STEP_GUIDE
    )

    @model_validator(mode="after")
    def _designer_rules(self) -> Self:
        _check(self.steps)
        return self


async def create_preview(ctx: ToolContext, args: CreateWorkflowArgs) -> Preview:
    await agent_versions(ctx, args.steps)
    return Preview(
        description=f"Build the workflow '{args.name}' with {len(args.steps)} steps",
        after=(
            "Draft in the workflow designer, not published: "
            + " → ".join(step.label for step in args.steps[:6])
            + ("…" if len(args.steps) > 6 else "")
            + "."
            + _agents_note(args.steps)
        ),
    )


async def create_execute(ctx: ToolContext, args: CreateWorkflowArgs, key: str):
    versions = await agent_versions(ctx, args.steps)
    document = document_for(args.steps, links_from(args.steps), versions)
    found = problems(document)
    if found:
        raise StepBlocked(found[0])

    try:
        definition = await publish.create_definition(
            organisation_id=ctx.organisation_id,
            name=args.name,
            channel_scope=args.channel_scope,
        )
        await build_on_canvas(ctx, definition, building.build_order(document))
    except KoraError as error:
        raise blocked_by(error, "Couldn't build the workflow.") from None

    result = {
        "workflow_id": str(definition.id),
        "name": definition.name,
        "steps": len(args.steps),
        "published": False,
        "link": f"/app/designer/workflows/{definition.id}",
    }

    return await effects.record(ctx, key, "create_workflow_draft", result)


register_write_tool(
    name="create_workflow_draft",
    domain="workflow_builder",
    label="Building the workflow",
    description=(
        "Build a new workflow (the steps a call or message goes through) as a "
        "draft in the workflow designer. The user watches the steps appear. "
        "Never publishes. Proposes a plan step. For an AI agent created in "
        "the same plan, call this in the same message, after "
        "create_voice_agent_draft, with the agent step's voice_agent_id set "
        "to '$step:1.voice_agent_id': don't wait for the agent to exist."
    ),
    permission=Permission.WORKFLOWS_EDIT,
    args_model=CreateWorkflowArgs,
    examples=(
        "Build a workflow for loan repayment calls",
        "Create a DAG workflow that verifies the caller then hands over",
        "Design a call flow for billing questions",
        "Make a workflow that routes angry callers to a person",
    ),
    mirrors="apps.workflows.views.post_definition",
    write=WriteContract(
        dry_run=create_preview,
        execute=create_execute,
        observe=observe,
        editable_fields=("name",),
    ),
)


# Update ------------------------------------------------------------------------


class StepChange(BaseModel):
    key: str = Field(description="The step to change.")
    label: str | None = Field(None, max_length=40)
    config: dict[str, str] | None = Field(
        None, description="Config values to set; the others stay."
    )
    voice_agent_id: UUID | None = None
    next: str | None = Field(None, description="Send this outcome somewhere else.")
    when_done: str | None = None
    when_handoff: str | None = None
    when_fallback: str | None = None
    when_true: str | None = None
    when_false: str | None = None
    when_rejected: str | None = None


class UpdateWorkflowArgs(BaseModel):
    workflow_id: UUID = Field(description="From list_workflows.")
    add_steps: list[WorkflowStep] = Field(default_factory=list, max_length=20)
    change_steps: list[StepChange] = Field(default_factory=list, max_length=20)
    remove_steps: list[str] = Field(
        default_factory=list,
        description=(
            "Keys of steps to take out, with their links. Point the steps "
            "that led to them somewhere else with change_steps."
        ),
    )

    @model_validator(mode="after")
    def _something(self) -> Self:
        if not (self.add_steps or self.change_steps or self.remove_steps):
            raise ValueError("Say what to change.")
        return self


def steps_of(document: dict) -> list[WorkflowStep]:
    steps = []
    for raw in document.get("nodes") or []:
        data = raw.get("data") or {}
        steps.append(
            WorkflowStep.model_construct(
                key=str(raw.get("id")),
                kind=data.get("kind"),
                label=str(data.get("label") or raw.get("id")),
                config=dict(data.get("config") or {}),
                voice_agent_id=None,
            )
        )

    return steps


def links_of(document: dict) -> list[WorkflowLink]:
    return [
        WorkflowLink(
            source=str(raw.get("source")),
            target=str(raw.get("target")),
            label=str(raw.get("label") or ""),
        )
        for raw in document.get("edges") or []
    ]


def changed(
    current: dict, args: UpdateWorkflowArgs
) -> tuple[list[WorkflowStep], list[WorkflowLink]]:
    """The steps and links after the change."""

    gone = set(args.remove_steps)
    steps = [step for step in steps_of(current) if step.key not in gone]
    by_key = {step.key: step for step in steps}
    for step in args.add_steps:
        if step.key in by_key:
            raise StepBlocked(f'The workflow already has a step "{step.key}".')

    keys = set(by_key) | {step.key for step in args.add_steps}

    links = [
        link
        for link in links_of(current)
        if link.source not in gone and link.target not in gone
    ]
    for change in args.change_steps:
        step = by_key.get(change.key)
        if step is None:
            raise StepBlocked(f'The workflow has no step "{change.key}".')
        if change.label is not None:
            step.label = change.label

        if change.config is not None:
            # An old draft may hold settings nothing reads. They go now, or the
            # step could never be put right.
            read = CONFIG_KEYS.get(step.kind, frozenset())
            saved = {name: value for name, value in step.config.items() if name in read}
            step.config = saved | change.config
            mistakes = config_mistakes(step)
            if mistakes:
                raise StepBlocked(mistakes[0])

        if change.voice_agent_id is not None:
            step.voice_agent_id = change.voice_agent_id

        rewired = WorkflowStep.model_construct(
            key=step.key,
            kind=step.kind,
            **{field: getattr(change, field) for field in OUTCOME_FIELDS},
        )

        mistakes = outcome_mistakes(rewired, keys)
        if mistakes:
            raise StepBlocked(mistakes[0])

        # Each outcome it names replaces the link that outcome took before.
        moved = {outcomes_for(step.kind)[field] for field in rewired.outcomes()}
        links = [
            link
            for link in links
            if not (link.source == step.key and link.label in moved)
        ] + links_from([rewired])

    for step in args.add_steps:
        mistakes = config_mistakes(step) + outcome_mistakes(step, keys)
        if mistakes:
            raise StepBlocked(mistakes[0])

    return steps + args.add_steps, links + links_from(args.add_steps)


async def _definition(ctx: ToolContext, workflow_id: UUID):
    try:
        return await publish.load_definition(
            organisation_id=ctx.organisation_id, definition_id=workflow_id
        )
    except KoraError:
        raise StepBlocked("That workflow isn't in your organisation.") from None


def _current(definition) -> dict:
    """The document a change starts from: the draft, or the live version
    when no draft is open."""

    if definition.active_version_id and not definition.draft_open:
        return definition.active_version.dag_json or {}
    return definition.draft_json or {}


def _change_words(args: UpdateWorkflowArgs) -> str:
    parts = []

    if args.add_steps:
        parts.append("add " + ", ".join(step.label for step in args.add_steps))
    if args.change_steps:
        parts.append("change " + ", ".join(step.key for step in args.change_steps))
    if args.remove_steps:
        parts.append("remove " + ", ".join(args.remove_steps))

    return "; ".join(parts)


async def update_preview(ctx: ToolContext, args: UpdateWorkflowArgs) -> Preview:
    definition = await _definition(ctx, args.workflow_id)
    current = _current(definition)
    steps, links = changed(current, args)
    versions = await agent_versions(ctx, steps)
    document = document_for(steps, links, versions)
    found = new_problems(current, document)
    if found:
        raise StepBlocked(f"After this change: {found[0]}")

    left = len(problems(document))
    live = definition.active_version_id and not definition.draft_open

    return Preview(
        description=f"Change the workflow '{definition.name}': {_change_words(args)}",
        before=f"{len(current.get('nodes') or [])} steps"
        + (", live" if definition.active_version_id else ", draft"),
        after=f"{len(steps)} steps in "
        + ("a new draft" if live else "the draft")
        + ", not published."
        + (f" Problems left to fix: {left}." if left else "")
        + _agents_note(args.add_steps),
    )


async def update_execute(ctx: ToolContext, args: UpdateWorkflowArgs, key: str):
    """Change a workflow's draft by redrawing it on the canvas.

    A published workflow with no draft gets one first, so what is live never
    changes. Problems that were already there are ignored, but a change that adds a
    new one is stopped. New steps are drawn one at a time so the user can watch
    them appear.
    """

    definition = await _definition(ctx, args.workflow_id)
    if definition.active_version_id and not definition.draft_open:
        # A live workflow is never edited in place: start a draft from it.
        definition = await publish.create_draft_from_version(
            organisation_id=ctx.organisation_id,
            definition_id=definition.id,
            version=definition.active_version.version_int,
            user_id=ctx.user_id,
        )

    current = definition.draft_json or {}
    steps, links = changed(current, args)
    versions = await agent_versions(ctx, steps)
    placed = {raw["id"]: raw for raw in current.get("nodes") or []}
    document = document_for(steps, links, versions, placed)
    found = new_problems(current, document)
    if found:
        raise StepBlocked(found[0])

    # What stays first, in one save; then each new step on its own.
    added = {step.key for step in args.add_steps}
    kept = {
        "schema_version": 1,
        "nodes": [node for node in document["nodes"] if node["id"] not in added],
        "edges": [
            edge
            for edge in document["edges"]
            if edge["source"] not in added and edge["target"] not in added
        ],
    }

    drafts = [kept] + building.build_order(document)[len(kept["nodes"]) :]

    try:
        await build_on_canvas(ctx, definition, drafts)
    except KoraError as error:
        raise blocked_by(error, "Couldn't change the workflow.") from None

    result = {
        "workflow_id": str(definition.id),
        "name": definition.name,
        "steps": len(steps),
        "published": False,
        "link": f"/app/designer/workflows/{definition.id}",
    }

    return await effects.record(ctx, key, "update_workflow_draft", result)


register_write_tool(
    name="update_workflow_draft",
    domain="workflow_builder",
    label="Updating the workflow",
    description=(
        "Change a workflow's draft: add, change or remove steps, and where "
        "each step's outcomes go. Read get_workflow first for its step keys. "
        "A live workflow gets a new draft; it never changes live. Proposes a "
        "plan step. " + STEP_GUIDE
    ),
    permission=Permission.WORKFLOWS_EDIT,
    args_model=UpdateWorkflowArgs,
    mirrors="apps.workflows.views.put_draft",
    examples=(
        "Add a verification step to the support workflow",
        "Send angry callers to a person in the billing flow",
        "Remove the timer from the workflow",
    ),
    write=WriteContract(
        dry_run=update_preview,
        execute=update_execute,
        observe=observe,
    ),
)
