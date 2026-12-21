"""Every read operation has a tool, an exclusion with a reason, or a place
on the backlog (AK18, ASK-TOOL-22)."""

import pytest

from apps.assistant.tools import registry
from apps.assistant.tools.coverage import (
    candidate_rows,
    coverage_rows,
    failures,
    stale_exclusions,
    unclassified,
)
from apps.assistant.tools.exclusions import EXCLUDED, NOT_YET

pytestmark = pytest.mark.unit


def test_every_read_operation_is_covered_excluded_or_on_the_backlog():
    # Add a tool, or add the route to tools/exclusions.py with a reason.
    assert unclassified(candidate_rows()) == []


def test_nothing_listed_is_gone_or_already_covered():
    assert stale_exclusions(candidate_rows()) == []


def test_a_route_is_excluded_or_on_the_backlog_never_both():
    assert EXCLUDED.keys().isdisjoint(NOT_YET.keys())


def test_every_reason_is_a_sentence():
    assert all(len(reason) > 15 for reason in (*EXCLUDED.values(), *NOT_YET.values()))


def test_no_tool_is_laxer_than_the_route_it_mirrors():
    assert failures(coverage_rows()) == []


def test_new_tools_say_what_questions_they_answer():
    for name in (
        "messaging_channels",
        "support_cases",
        "support_case",
        "security_audit",
        "subscription_plan",
        "credit_history",
        "campaign_funnel",
    ):
        spec = registry.get(name)
        assert spec is not None, name
        assert len(spec.examples) >= 2, name
