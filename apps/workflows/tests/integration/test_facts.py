"""A "Check something" step sees the conversation's real facts."""

import pytest

from apps.workflows.services.facts import FACTS, conversation_facts
from apps.workflows.tests.integration.test_node_results import _apply, _run
from apps.workflows.tests.integration.test_s12_workflows import _node
from testkit import factories

pytestmark = pytest.mark.integration


async def _check(run, expression="state.verified == true", **state):
    if state:
        run.state_json = {**run.state_json, **state}
        await run.asave()

    result = await _apply(run, _node("check", "condition", expression=expression))
    return result["output"]


async def test_the_identity_check_is_real(db, organisation, interaction):
    run = await _run(organisation, interaction)
    assert (await _check(run))["value"] is False
    interaction.customer_verified = True
    await interaction.asave()
    assert (await _check(run))["value"] is True


async def test_no_conversation_is_not_verified_and_not_an_error(db, organisation):
    output = await _check(await _run(organisation))
    assert (output["ok"], output["value"]) == (True, False)


async def test_what_the_run_holds_wins_but_a_blank_does_not(
    db, organisation, interaction
):
    run = await _run(organisation, interaction)
    voice = 'state.channel == "voice"'
    assert (await _check(run, voice, channel=""))["value"] is True
    assert (await _check(run, voice, channel="digital"))["value"] is False


async def test_facts_cover_the_list_and_stay_in_the_workspace(
    db, organisation, interaction
):
    facts = await conversation_facts(
        organisation_id=organisation.id, interaction_id=interaction.id
    )
    assert set(facts) == {fact.key for fact in FACTS}
    assert facts["customer_known"] is (interaction.customer_id is not None)
    other = await factories.OrganisationFactory.create()
    assert (
        await conversation_facts(
            organisation_id=other.id, interaction_id=interaction.id
        )
        == {}
    )
