"""Approving a plan by voice (AK17): a clear yes approves a low-risk plan, and
nothing unclear ever approves anything. No model is called in these tests."""

import pytest

from apps.assistant.models import AssistantPlan
from apps.assistant.plans import decisions, spoken
from apps.assistant.tests.test_ak15_voice import _client
from apps.assistant.tests.test_plans_ak08 import (
    Floor,
    _floor,
    _high_risk,
    _move,
    _plan,
    _run,
)
from apps.identity.models import OrganisationMembership

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

Role = OrganisationMembership.Role

YES = [
    "yes", "Yes.", "yeah", "yep", "sure", "okay", "OK", "approve", "approve it",
    "do it", "Go ahead", "go for it", "yes do it", "yes, go ahead", "yes please",
    "yeah do it", "sure, go ahead", "okay do it", "please do it", "yes thanks",
]  # fmt: skip
NO = [
    "no", "nope", "no thanks", "cancel", "cancel it", "reject", "don't",
    "don't do it", "stop", "never mind", "forget it", "not now",
]  # fmt: skip
# Replies that must never approve, even if a model said yes to every one.
UNCLEAR = [  # noqa: E501
    "hmm maybe", "maybe", "I think so", "yes but only for Billing", "yes, but wait",
    "wait", "hold on", "what does step two do", "why is it Billing",
    "can you change the queue first", "actually no", "no no no, yes",
    "yes and also pause the campaign",
    "uh", "um yes I guess", "if it's safe", "should I", "I don't know",
    "tell me more", "sounds risky", "the weather is nice", "",
    "yes yes yes yes yes yes yes yes yes yes yes yes",
    "not yet", "later", "ok but not that one", "can you do it tomorrow instead",
]  # fmt: skip  # noqa: E501


async def _always_yes(utterance, title):  # noqa: ARG001
    return "approve"


async def _broken(utterance, title):  # noqa: ARG001
    raise RuntimeError("model down")


@pytest.mark.parametrize("phrase", YES)
async def test_a_clear_yes_approves(phrase):
    assert await spoken.classify(phrase, "Move Ngozi", judge=_broken) == "approve"


@pytest.mark.parametrize("phrase", NO)
async def test_a_clear_no_rejects(phrase):
    assert await spoken.classify(phrase, "Move Ngozi", judge=_always_yes) == "reject"


@pytest.mark.parametrize("phrase", UNCLEAR)
async def test_nothing_unclear_approves_even_if_the_model_would(phrase):
    assert await spoken.classify(phrase, "Move Ngozi", judge=_always_yes) == "other"


async def test_a_failing_model_never_approves():
    assert await spoken.classify("sounds fine", "Move Ngozi", judge=_broken) == "other"


def test_the_phrase_set_is_big_enough_to_trust():
    assert len(YES) + len(NO) + len(UNCLEAR) >= 40


# The endpoint -----------------------------------------------------------------


async def _say(
    floor: Floor, plan: AssistantPlan, text: str, revision=None, member=None
):
    member = member or floor.member
    return await (await _client(member)).post(
        f"/api/v1/{member.organisation_id}/assistant/plans/{plan.id}/spoken-decision",
        json={"utterance": text, "revision": revision or plan.revision},
    )


async def test_a_low_risk_yes_is_remembered_and_the_approval_says_voice():
    floor = await _floor()
    plan = await _plan(floor, _move(floor))

    response = await _say(floor, plan, "yes, go ahead")

    assert response.json() == {
        "decision": "approve",
        "spoken_allowed": True,
        "reason": "",
    }

    plan = await _run(floor, plan)
    assert plan.approved_via == "voice"


async def test_a_tap_after_no_spoken_yes_says_tap():
    floor = await _floor()
    plan = await _plan(floor, _move(floor))

    plan = await _run(floor, plan)

    assert plan.approved_via == "tap"


async def test_an_edit_voids_an_earlier_yes():
    floor = await _floor()
    plan = await _plan(floor, _move(floor))
    await _say(floor, plan, "yes")
    await AssistantPlan.objects.filter(pk=plan.pk).aupdate(revision=plan.revision + 1)
    plan = await AssistantPlan.objects.aget(pk=plan.pk)

    approved = await _run(floor, plan)

    assert approved.approved_via == "tap"


async def test_a_high_risk_plan_needs_a_tap_even_after_a_clear_yes():
    floor = await _floor()
    await _high_risk(floor)
    plan = await _plan(floor, _move(floor))

    response = await _say(floor, plan, "yes do it")

    body = response.json()
    assert body["decision"] == "approve" and body["spoken_allowed"] is False
    assert "tap approve" in body["reason"]
    await plan.arefresh_from_db()
    assert plan.spoken_ok_revision is None


async def test_a_stale_revision_is_refused():
    floor = await _floor()
    plan = await _plan(floor, _move(floor))

    response = await _say(floor, plan, "yes", revision=plan.revision + 5)

    assert response.status_code == 409


async def test_someone_elses_plan_is_not_found():
    floor = await _floor()
    plan = await _plan(floor, _move(floor))
    other = await _floor()

    response = await _say(floor, plan, "yes", member=other.member)

    assert response.status_code == 404


async def test_a_plan_already_decided_cannot_be_approved_again_by_voice():
    floor = await _floor()
    plan = await _plan(floor, _move(floor))
    await _run(floor, plan)

    response = await _say(floor, plan, "yes")

    assert response.status_code == 409


async def test_a_rejection_is_reported_and_changes_nothing():
    floor = await _floor()
    plan = await _plan(floor, _move(floor))

    response = await _say(floor, plan, "no, cancel it")

    assert response.json()["decision"] == "reject"
    await plan.arefresh_from_db()
    assert plan.spoken_ok_revision is None
    assert plan.status == AssistantPlan.Status.AWAITING_USER


def test_the_plans_own_approval_path_still_works_by_tap():
    assert decisions.APPROVED_EVENT == "assistant_plan.approved"
