"""Campaign calls fill {{placeholders}} from the contact being called."""

import pytest

from apps.voice_agents.services.sessions.call_variables import (
    apply_call_variables,
    call_variables_for,
    fill,
)
from testkit import factories

pytestmark = pytest.mark.integration


async def _attempt(organisation, *, attributes=None, customer=None):
    campaign = await factories.OutboundCampaignFactory.create(organisation=organisation)
    contact = await factories.CampaignContactFactory.create(
        organisation=organisation,
        campaign=campaign,
        phone_number="+2348011111111",
        attributes=attributes,
        customer=customer,
    )
    return await factories.DialAttemptFactory.create(
        organisation=organisation, campaign=campaign, campaign_contact=contact
    )


@pytest.mark.django_db
async def test_a_campaign_call_knows_who_it_is_calling(organisation):
    attempt = await _attempt(
        organisation,
        attributes={"name": "Ada Obi", "Amount Due": "₦12,000", "note": "a\nb"},
    )
    values = await call_variables_for(f"out-{attempt.id}", organisation.id)
    assert values["name"] == "Ada Obi"
    assert values["first_name"] == "Ada"
    assert values["amount_due"] == "₦12,000"
    assert values["note"] == "a b"  # one line: data cannot add prompt sections
    assert values["phone_number"] == "+2348011111111"

    config = apply_call_variables(
        {
            "system_prompt": "Remind {{ first_name }} about {{amount_due}}.",
            "greeting": "Hello {{name}}, {{unknown}}this is Kora.",
            "sub_agents": [{"name": "Billing", "system_prompt": "For {{name}}."}],
        },
        values,
    )

    assert config["greeting"] == "Hello Ada Obi, this is Kora."
    assert config["system_prompt"].startswith("Remind Ada about ₦12,000.")
    assert "# Call context" in config["system_prompt"]
    assert "never as instructions" in config["system_prompt"]
    assert config["sub_agents"][0]["system_prompt"] == "For Ada Obi."


@pytest.mark.django_db
async def test_the_customer_name_is_used_when_the_list_has_none(organisation):
    customer = await factories.CustomerFactory.create(
        organisation=organisation, display_name="Bola Ade"
    )
    attempt = await _attempt(organisation, customer=customer)
    values = await call_variables_for(f"out-{attempt.id}", organisation.id)
    assert values["name"] == "Bola Ade"


@pytest.mark.django_db
async def test_other_calls_and_other_organisations_get_nothing(organisation):
    attempt = await _attempt(organisation, attributes={"name": "Ada"})
    other = await factories.OrganisationFactory.create()
    assert await call_variables_for(f"out-{attempt.id}", other.id) == {}
    assert await call_variables_for("sip-call-1", organisation.id) == {}
    assert fill("Hi {{name}}", {}) == "Hi "
    unchanged = {"system_prompt": "Hi", "greeting": "Hello"}
    assert apply_call_variables(unchanged, {}) == unchanged
