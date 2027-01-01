"""Explains what the checks found to someone who runs a business, not a server.

``graph.py`` and ``references.py`` decide what is wrong. This says what each
finding means for a customer, how to fix it, and which fixes are certain
enough to offer as one click. The designer and Ask Kora show the same words.
"""

from dataclasses import dataclass, field
from uuid import UUID

from apps.contact_centres.models import Queue
from apps.workflows.services.agent_versions import named_agent_versions
from apps.workflows.services.checks.graph import CONFIG_KEYS


@dataclass(frozen=True)
class Words:
    """``{step}`` is the step's name and ``{about}`` the finding's own detail."""

    title: str
    detail: str
    fix: str


# What an agent step's outcomes mean, for a path that isn't drawn.
_ENDINGS = {
    "end_interaction": "the conversation ends normally",
    "handoff": "the customer asks for a person",
    "max_turns": "the conversation reaches its turn limit",
    "idle_timeout": "the customer goes quiet",
}

# What a step that isn't built yet would leave undone.
_UNAVAILABLE = {
    "verify": Words(
        "This identity check doesn't work yet",
        "“{step}” would let everyone through without checking who they are.",
        "Remove it. Your AI agent can check callers itself if “Verify the "
        "caller” is switched on for that agent.",
    ),
    "question": Words(
        "This question would never be asked",
        "Steps like “{step}” don't work yet, so the customer would hear nothing.",
        "Remove it, and add the question to your AI agent's instructions instead.",
    ),
}

WORDS: dict[str, Words] = {
    # The drawing as a whole
    "document_damaged": Words(
        "Part of this workflow can't be read",
        "Something was saved in a way Kora doesn't understand, so the workflow "
        "can't run.",
        "Undo your last change. If this stays, build the workflow again or "
        "contact Kora support.",
    ),
    "line_loose": Words(
        "A line isn't connected at both ends",
        "It leads to a step that is no longer here, so it does nothing.",
        "Remove the loose line.",
    ),
    "trigger_missing": Words(
        "Nothing starts this workflow",
        "Without a starting step it would never run.",
        "Add a Trigger from the list of steps, then choose what starts it.",
    ),
    "trigger_extra": Words(
        "This workflow starts in more than one place",
        "Kora wouldn't know which start to use.",
        "Keep one Trigger and delete the others.",
    ),
    "end_missing": Words(
        "This workflow never finishes",
        "Kora needs to know when the work is done, and how it turned out.",
        "Add an End step and connect the last step to it.",
    ),
    "end_unreachable": Words(
        "No path reaches the end",
        "Every conversation would stop partway through.",
        "Connect the steps so at least one path leads from the start to an End step.",
    ),
    "loop": Words(
        "The steps go round in a circle",
        "A conversation could repeat the same steps and never finish.",
        "Find the line that leads back to an earlier step and delete it.",
    ),
    # How this workflow starts
    "start_event_missing": Words(
        "Nothing starts this workflow yet",
        "“{step}” doesn't say what should start it, so it would never run.",
        "Open the step and choose a starting event, such as an inbound call.",
    ),
    "start_unknown": Words(
        "Nothing starts this workflow",
        "“{step}” waits for something Kora never sends, so it would never run.",
        "Open the step and choose a starting event from the list.",
    ),
    "start_unavailable": Words(
        "Workflows can't start from a message yet",
        "Customers who write in would not reach this workflow.",
        "To answer messages, attach an AI agent to the messaging channel. Or "
        "choose a different start here.",
    ),
    "filter_invalid": Words(
        "The rule on the starting step can't be read",
        "Kora can't tell which conversations “{step}” should start for.",
        "Open the step and correct the filter, or clear it to start every time.",
    ),
    "call_not_answered_by_agent": Words(
        "The caller won't wait for this step",
        "Calls are answered straight away, so “{step}” runs while the caller "
        "is already talking.",
        "Put an AI agent straight after the start.",
    ),
    # Any step
    "step_damaged": Words(
        "This step can't be read",
        "“{step}” was saved in a way Kora doesn't understand, so it can't run.",
        "Delete the step and add it again.",
    ),
    "step_unavailable": Words(
        "This step doesn't work yet",
        "“{step}” would do nothing when a conversation reaches it.",
        "Remove it to publish.",
    ),
    "setting_unread": Words(
        "This step has an old setting that does nothing",
        "Something saved on “{step}” is ignored, so the step may not do what "
        "you expect.",
        "Remove the old setting, then check the step's other settings.",
    ),
    "step_unreachable": Words(
        "Nothing leads to this step",
        "“{step}” would never run.",
        "Draw a line to it from an earlier step, or delete it.",
    ),
    "step_dead_end": Words(
        "Nothing happens after this step",
        "Conversations that reach “{step}” would stop there.",
        "Drag from the dot on its right side to the next step.",
    ),
    # Paths
    "path_unnamed": Words(
        "A path doesn't say when to take it",
        "“{step}” can end in several ways, and one line leaving it has no label.",
        "Click the line's label and choose when to take it.",
    ),
    "extra_path": Words(
        "Only one of these paths is ever used",
        "“{step}” has several lines with no label. Kora always takes the first one.",
        "Delete the lines you don't need, or label them.",
    ),
    "problem_path_missing": Words(
        "There's no plan for when this step fails",
        "If “{step}” doesn't work, the workflow stops and the customer may be "
        "left with nobody.",
        "Draw another line from the step, label it “error”, and connect it to "
        "what should happen instead.",
    ),
    "fallback_missing": Words(
        "There's no plan for when the agent gets stuck",
        "If the AI agent in “{step}” can't continue, the customer would be left "
        "with nobody.",
        "Draw a line from the step, label it “fallback”, and connect it to a "
        "hand-over or an End step.",
    ),
    "exit_unmatched": Words(
        "One ending has nowhere to go",
        "“{step}” has no path for when {about}.",
        "Draw a line from the step for that ending and label it.",
    ),
    "approved_path_missing": Words(
        "Nothing happens when this is approved",
        "“{step}” only has a path for when the request is declined.",
        "Draw a line from the step for when it is approved, and leave it "
        "without a label.",
    ),
    # AI agents
    "agent_missing": Words(
        "No AI agent is chosen",
        "“{step}” has nobody to talk to the customer.",
        "Open the step and choose a published agent.",
    ),
    "agent_not_found": Words(
        "The AI agent is no longer here",
        "“{step}” uses an agent that was removed, so nobody would talk to the "
        "customer.",
        "Open the step and choose another agent.",
    ),
    "agent_not_published": Words(
        "{about} isn't published yet",
        "“{step}” uses a version of this agent that is still a draft, so it "
        "can't talk to customers.",
        "Test and publish the agent, then come back here.",
    ),
    "channel_invalid": Words(
        "This step doesn't say how the agent talks",
        "“{step}” has a channel Kora doesn't know.",
        "Open the step and choose Voice or Messaging.",
    ),
    # Handing over to a person
    "queue_missing": Words(
        "Customers handed over here would reach nobody",
        "“{step}” isn't linked to a queue, so none of your team would get the "
        "conversation.",
        "Choose the queue that should take these customers.",
    ),
    "queue_not_found": Words(
        "Customers handed over here would reach nobody",
        "“{step}” uses a queue that no longer exists.",
        "Open the step and choose another queue.",
    ),
    "queue_switched_off": Words(
        "{about} is switched off",
        "Customers handed over by “{step}” wouldn't reach the team you chose.",
        "Switch the queue on, or open the step and choose another one.",
    ),
    # Waits, rules, actions and approvals
    "wait_invalid": Words(
        "This wait has no length",
        "Kora can't tell how long “{step}” should pause.",
        "Open the step and enter a whole number of seconds, such as 30.",
    ),
    "rule_invalid": Words(
        "Kora can't read this rule",
        "“{step}” can't decide which path to take, so the workflow would stop here.",
        "Open the step and choose what to check, how to compare it, and the value.",
    ),
    "action_missing": Words(
        "This step has nothing to do",
        "“{step}” doesn't say which action to run.",
        "Open the step and enter the action it should run.",
    ),
    "action_unavailable": Words(
        "This action can't be used right now",
        "What “{step}” runs isn't connected, or is switched off.",
        "Switch it on under Integrations, or change the action on the step.",
    ),
    "approval_policy_missing": Words(
        "This step doesn't say what needs approval",
        "Nobody would know what “{step}” is asking them to approve.",
        "Open the step and enter the action code, such as refund.",
    ),
    "approval_amount_invalid": Words(
        "The amount to approve isn't a number",
        "Nobody can approve “{step}” without a clear amount.",
        "Open the step and enter the amount in digits only, such as 10000.",
    ),
    "approval_policy_not_found": Words(
        "There's no approval rule for this",
        "Kora doesn't know who may approve “{step}”, so nobody would be asked.",
        "Open the step and check the action code. Kora support can set up a new "
        "approval rule.",
    ),
    "approval_policy_people_only": Words(
        "Only people can ask for this approval",
        "The approval rule used by “{step}” doesn't accept requests from a workflow.",
        "Open the step and use another action code, or ask Kora support to "
        "change the rule.",
    ),
    "approval_amount_too_high": Words(
        "The amount is over the limit",
        "“{step}” asks for more than its approval rule allows, so it would be refused.",
        "Open the step and enter a lower amount.",
    ),
    "clean": Words(
        "No problems found", "Every step is connected and filled in.", "Publish it."
    ),
}


@dataclass
class _Step:
    kind: str = ""
    label: str = ""
    config: dict = field(default_factory=dict)

    def setting(self, name: str) -> str:
        return str(self.config.get(name) or "").strip()

    def unread(self) -> list[str]:
        """Saved settings that nothing reads."""

        known = CONFIG_KEYS.get(self.kind, frozenset())
        return sorted(str(name) for name in self.config if name not in known)


async def explain(*, organisation_id, document: dict, issues: list[dict]) -> list[dict]:
    """The same findings with ``title``, ``detail``, ``fix`` and ``actions``,
    leaving out any that only repeat another."""

    steps = _steps(document)
    explained = []
    for item in _without_repeats(issues):
        step = steps.get(item.get("node_id") or "", _Step())
        actions, about = await _actions(organisation_id, document, item, step)
        words = _words(item, step)
        shown = {"step": step.label, "about": about}
        explained.append(
            item
            | {
                "title": words.title.format(**shown),
                "detail": words.detail.format(**shown),
                "fix": words.fix.format(**shown),
                "actions": actions,
            }
        )

    return _one_queue_problem(explained)


def _steps(document) -> dict[str, _Step]:
    """The steps by id. Damaged ones are skipped, since they are reported elsewhere."""

    raw_nodes = document.get("nodes") if isinstance(document, dict) else None
    steps = {}
    for raw in raw_nodes if isinstance(raw_nodes, list) else []:
        data = raw.get("data") if isinstance(raw, dict) else None
        if not isinstance(data, dict):
            continue

        config = data.get("config")
        steps[str(raw.get("id") or "")] = _Step(
            kind=str(data.get("kind") or ""),
            label=str(data.get("label") or "This step"),
            config=config if isinstance(config, dict) else {},
        )

    return steps


def _words(item: dict, step: _Step) -> Words:
    code = item.get("code") or ""
    if code == "step_unavailable" and step.kind in _UNAVAILABLE:
        return _UNAVAILABLE[step.kind]

    return WORDS[code]


def _without_repeats(issues: list[dict]) -> list[dict]:
    """One finding per cause: the same words twice, or advice about a step
    that has to go anyway, only make the list look longer."""

    going = {i.get("node_id") for i in issues if i.get("code") == "step_unavailable"}
    seen = set()
    kept = []
    for item in issues:
        code, node_id = item.get("code"), item.get("node_id")
        if code == "call_not_answered_by_agent" and node_id in going:
            continue

        key = (code, node_id, item.get("about"))
        if key not in seen:
            seen.add(key)
            kept.append(item)

    return kept


def _one_queue_problem(items: list[dict]) -> list[dict]:
    """A queue saved under the wrong name is found twice, as no queue and as an
    unread setting. When its one fix clears both, it is one problem."""

    fixed = {
        item["node_id"]
        for item in items
        if item.get("code") == "queue_missing" and item["actions"]
    }
    return [
        item
        for item in items
        if not (item.get("code") == "setting_unread" and item["node_id"] in fixed)
    ]


async def _actions(
    organisation_id, document: dict, item: dict, step: _Step
) -> tuple[list[dict], str]:
    """The fixes that need no decision, and the name the words mention."""

    code, node_id = item.get("code"), item.get("node_id")
    about = item.get("about") or ""

    if code == "line_loose":
        return [{"kind": "remove_loose_lines", "label": "Remove loose line"}], about

    if code == "step_unavailable" and _paths_out(document, node_id) <= 1:
        return [
            {"kind": "remove_step", "label": "Remove step", "node_id": node_id}
        ], about

    if code == "setting_unread":
        return [_set("Remove old setting", node_id, step)], about
    if code == "exit_unmatched":
        return [], _ENDINGS.get(about, "it ends another way")

    if code == "action_unavailable":
        href = "/app/settings/integrations?tab=sources"
        return [_open("Open Integrations", href)], about

    if code == "queue_missing":
        return await _misplaced_queue(organisation_id, node_id, step), about

    if code == "queue_switched_off":
        queue = await _queue(organisation_id, step.setting("queue"))
        name = queue.name if queue else "The queue"
        href = f"/app/supervisor/queues/{queue.id}" if queue else ""

        return [_open(f"Open {name}", href)] if queue else [], name

    if code == "agent_not_published":
        return await _unpublished_agent(organisation_id, node_id, step)

    return [], about


def _open(label: str, href: str) -> dict:
    return {"kind": "open", "label": label, "href": href}


def _set(label: str, node_id, step: _Step, **config: str) -> dict:
    """Save these settings on the step, and blank the ones nothing reads."""

    cleared = dict.fromkeys(step.unread(), "")
    return {
        "kind": "set",
        "label": label,
        "node_id": node_id,
        "config": cleared | config,
    }


def _paths_out(document: dict, node_id) -> int:
    """How many different steps a step leads to."""

    edges = document.get("edges")
    return len(
        {
            str(edge.get("target"))
            for edge in (edges if isinstance(edges, list) else [])
            if isinstance(edge, dict) and edge.get("source") == node_id
        }
    )


async def _queue(organisation_id, saved: str) -> Queue | None:
    try:
        queue_id = UUID(saved)
    except ValueError:
        return None
    return await Queue.objects.filter(
        pk=queue_id, organisation_id=organisation_id
    ).afirst()


async def _misplaced_queue(organisation_id, node_id, step: _Step) -> list[dict]:
    """Earlier drafts saved the queue as ``queue_id``, which nothing reads."""

    queue = await _queue(organisation_id, step.setting("queue_id"))
    if queue is None or not queue.is_active:
        return []

    return [_set(f"Use {queue.name}", node_id, step, queue=str(queue.id))]


async def _unpublished_agent(
    organisation_id, node_id, step: _Step
) -> tuple[list[dict], str]:
    rows = await named_agent_versions(
        organisation_id=organisation_id, ids=[UUID(step.setting("agent_version_id"))]
    )
    if not rows:
        return [], "The AI agent"

    (agent,) = rows
    name = agent["agent_name"]
    actions = [_open(f"Open {name}", f"/app/designer/voice-agents/{agent['agent_id']}")]

    if agent["live_version_id"]:
        label = f"Use version {agent['live_version']}, which is live"
        actions.append(
            _set(label, node_id, step, agent_version_id=agent["live_version_id"])
        )

    return actions, name
