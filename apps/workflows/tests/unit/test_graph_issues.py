"""The exact issue list, wording and order of the canvas validator."""

import pytest

from apps.workflows.services.checks.graph import issues_for

pytestmark = pytest.mark.unit

OK = ("info", "No structural problems found in this draft.")


def _node(node_id, kind, label=None, **config):
    data = {"kind": kind, "config": config}

    if label:
        data["label"] = label

    return {"id": node_id, "type": "cx", "data": data}


def _edge(source, target, label=None):
    edge = {"source": source, "target": target}

    if label:
        edge["label"] = label

    return edge


def _trigger(node_id="t", **config):
    return _node(node_id, "trigger", event="interaction.completed", **config)


def _doc(nodes, edges, version=1):
    return {"schema_version": version, "nodes": nodes, "edges": edges}


def _found(document):
    return [(item["severity"], item["message"]) for item in issues_for(document)]


def test_document_that_is_not_an_object():
    assert _found([]) == [("error", "Workflow document must be an object.")]


def test_missing_lists_stops_early():
    assert _found({"schema_version": 2, "nodes": []}) == [
        ("error", "schema_version must be 1."),
        ("error", "Workflow needs nodes and edges."),
    ]


def test_clean_draft_only_reports_the_info_line():
    document = _doc([_trigger(), _node("e", "end")], [_edge("t", "e")])
    assert _found(document) == [OK]


def test_node_problems_come_in_node_order_then_counts():
    document = _doc(
        [
            "nope",
            {"type": "cx", "data": {"kind": "end"}},
            _node("x", "mystery"),
            _node("x", "end"),
            {"id": "y", "type": "other", "data": {"kind": "end"}},
            _node("c", "condition", expression=1),
            _node("a", "agent", "Helper", channel="fax"),
        ],
        [],
        version=None,
    )

    found = _found(document)
    assert found[:5] == [
        ("error", "schema_version must be 1."),
        ("error", "A node is not an object."),
        ("error", "Each node needs a unique id."),
        ("error", 'Node "x" has an unknown kind.'),
        ("error", "Each node needs a unique id."),
    ]

    assert found[5:7] == [
        ("error", 'Node "y" has an unknown kind.'),
        ("error", 'Node "c" config values must be strings.'),
    ]
    assert found[7][0] == "error"
    assert found[7][1].startswith('"c": ')

    assert found[8:] == [
        ("error", 'Agent node "Helper" needs an agent version.'),
        ("error", 'Agent node "Helper" channel must be voice or digital.'),
        ("error", "Workflow needs a single trigger node."),
        ("error", "Workflow needs at least one end node."),
    ]


def test_trigger_needs_an_event_and_a_valid_filter():
    document = _doc(
        [_node("t", "trigger", filter="("), _node("e", "end")], [_edge("t", "e")]
    )
    found = _found(document)
    assert found[0] == ("error", "Trigger needs a starting event.")
    assert found[1][1].startswith("Trigger filter: ")
    assert len(found) == 2


def test_edges_labels_and_cycle_order():
    document = _doc(
        [
            _trigger(),
            _node("c", "condition", "Check", expression='state.channel == "voice"'),
            _node("e", "end"),
        ],
        [
            "nope",
            _edge("t", "ghost"),
            _edge("t", "c"),
            _edge("c", "e"),
            _edge("c", "t"),
        ],
    )
    assert _found(document) == [
        ("error", "A connection is not an object."),
        ("error", "Some connections reference missing nodes."),
        (
            "error",
            '"Check" has a path with no label. Name it on the line so the run '
            "knows when to take it.",
        ),
        ("error", "Cycle detected."),
        (
            "warning",
            '"t" has 2 paths with no name. Only the first is ever taken.',
        ),
    ]


def test_reachability_outgoing_and_agent_exits_interleave_by_node():
    document = _doc(
        [
            _trigger(),
            _node("a", "agent", "Bot", agent_version_id="v", exit_on="handoff"),
            _node("q", "timer", "Ask", seconds="5"),
            _node("b", "agent", agent_version_id="v", exit_on="fallback"),
            _node("o", "timer", seconds="5"),
            _node("e", "end"),
        ],
        [_edge("t", "a"), _edge("a", "q", "handoff"), _edge("t", "b")],
    )
    assert _found(document) == [
        ("warning", '"o" can\'t be reached from the trigger.'),
        ("warning", '"e" can\'t be reached from the trigger.'),
        ("error", "No end node is reachable from the trigger."),
        (
            "warning",
            '"t" has 2 paths with no name. Only the first is ever taken.',
        ),
        ("error", 'Agent node "Bot" needs an outgoing edge labeled fallback.'),
        ("warning", '"Ask" has no outgoing connection.'),
        ("warning", '"b" has no outgoing connection.'),
        ("error", 'Agent node "b" needs a fallback edge.'),
    ]


def test_default_agent_exits_warn_for_each_missing_edge():
    document = _doc(
        [_trigger(), _node("a", "agent", agent_version_id="v"), _node("e", "end")],
        [_edge("t", "a"), _edge("a", "e", "fallback")],
    )
    found = _found(document)
    # The two exit warnings come from a set, so their order is not fixed.
    assert sorted(found[:2]) == [
        (
            "warning",
            'Agent node "a" declares exit "end_interaction" without a matching edge.',
        ),
        ("warning", 'Agent node "a" declares exit "handoff" without a matching edge.'),
    ]

    assert found[2:] == [OK]


def test_reachability_is_skipped_without_a_single_trigger():
    document = _doc([_node("q", "timer", seconds="5"), _node("e", "end")], [])
    assert _found(document) == [("error", "Workflow needs a single trigger node.")]


@pytest.mark.parametrize("version", ["abc", [1], {"v": 1}, float("inf")])
def test_unreadable_schema_version_is_an_issue_not_a_crash(version):
    document = _doc([_trigger(), _node("e", "end")], [_edge("t", "e")], version)
    assert _found(document) == [("error", "schema_version must be 1.")]


@pytest.mark.parametrize("kind", [["agent"], {"name": "agent"}])
def test_kind_that_is_a_list_or_object_is_an_unknown_kind(kind):
    document = _doc(
        [_trigger(), _node("x", kind), _node("e", "end")],
        [_edge("t", "x"), _edge("x", "e")],
    )
    assert _found(document) == [("error", 'Node "x" has an unknown kind.')]


# --- What really runs ---------------------------------------------------------


def _only(document, code):
    found = [item for item in issues_for(document) if item.get("code") == code]
    assert len(found) == 1, issues_for(document)
    return found[0]


def _step(kind, *edges, event="interaction.completed", **config):
    """Start → the step "s" → finish, plus any other lines out of the step."""

    return _doc(
        [_node("t", "trigger", event=event), _node("s", kind, **config), END],
        [_edge("t", "s"), *(edges or [_edge("s", "e")])],
    )


END = _node("e", "end", outcome="resolved")
GOOD = {
    "human": {"queue": "q"},
    "action": {"operation": "get_balance"},
    "approval": {"action": "refund", "amount": "10"},
}


@pytest.mark.parametrize(
    ("document", "code", "node_id"),
    [
        (_step("human"), "queue_missing", "s"),
        (_step("human", queue="  "), "queue_missing", "s"),
        (_step("human", queue_id="q"), "setting_unread", "s"),
        (_step("question", prompt="Hi"), "step_unavailable", "s"),
        (_step("verify", method="otp"), "step_unavailable", "s"),
        (_step("subgraph"), "step_unavailable", "s"),
        (_step("timer"), "wait_invalid", "s"),
        (_step("timer", seconds="1.5"), "wait_invalid", "s"),
        (_step("timer", seconds="-1"), "wait_invalid", "s"),
        (_step("action"), "action_missing", "s"),
        (_step("approval", amount="10"), "approval_policy_missing", "s"),
        (_step("approval", action="refund"), "approval_amount_invalid", "s"),
        (
            _step("approval", action="refund", amount="NaN"),
            "approval_amount_invalid",
            "s",
        ),
        (
            _step("approval", action="refund", amount="10,000"),
            "approval_amount_invalid",
            "s",
        ),
        (
            _step("approval", _edge("s", "e", "rejected"), **GOOD["approval"]),
            "approved_path_missing",
            "s",
        ),
        (_step("agent"), "agent_missing", "s"),
        (_step("timer", seconds="0", event="call.maybe"), "start_unknown", "t"),
        (
            _step("timer", seconds="0", event="inbound.message"),
            "start_unavailable",
            "t",
        ),
    ],
)
def test_a_step_that_would_not_work_blocks_publishing(document, code, node_id):
    found = _only(document, code)
    assert (found["severity"], found["node_id"]) == ("error", node_id)


@pytest.mark.parametrize("kind", ["human", "action", "approval"])
def test_no_path_for_a_problem_is_a_warning(kind):
    found = _only(_step(kind, **GOOD[kind]), "problem_path_missing")
    assert (found["severity"], found["node_id"]) == ("warning", "s")
    covered = _step(kind, _edge("s", "e"), _edge("s", "e", "error"), **GOOD[kind])
    assert _found(covered) == [OK]


def test_a_second_unnamed_path_is_a_warning():
    lines = [{"id": "a", **_edge("s", "e")}, {"id": "b", **_edge("s", "e")}]
    found = _only(_step("timer", *lines, seconds="5"), "extra_path")
    assert (found["severity"], found["edge_id"]) == ("warning", "b")


@pytest.mark.parametrize("event", ["inbound.voice", "campaign.dial"])
def test_a_call_that_no_agent_answers_first_is_a_warning(event):
    found = _only(
        _step("timer", seconds="5", event=event), "call_not_answered_by_agent"
    )
    assert (found["severity"], found["node_id"]) == ("warning", "s")


def test_blank_unread_settings_are_left_alone():
    document = _step("timer", seconds="5", queue_id="")
    assert _found(document) == [OK]
