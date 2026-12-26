"""Rules can name a step the designer made, and nothing else got looser."""

import pytest

from apps.workflows.services.expressions import ExprError, evaluate

pytestmark = pytest.mark.unit

STATE = {"node": {"node-abc-100": {"status": "success"}, "act": {"ok": True}}}


def test_a_step_can_be_named_by_its_id():
    assert evaluate('node["node-abc-100"].status == "success"', STATE)
    assert not evaluate('node["gone"].status == "success"', STATE)


def test_rules_written_before_still_work():
    assert evaluate("node.act.ok == true", STATE)
    assert evaluate('state.a == "x" and not (state.b > 2)', {"a": "x", "b": 1})


@pytest.mark.parametrize(
    "source",
    [
        'node["x"]() == 1',
        'node["x"].y() == 1',
        "node[x].y == 1",
        'node["x" == 1',
        'node["__class__"].x == 1',
        'state["verified"] == true',
        "state.__class__ == 1",
        'node["x"]["y"] == 1',
        "[1] == 1",
    ],
)
def test_everything_else_is_still_refused(source):
    with pytest.raises(ExprError):
        evaluate(source, STATE)
