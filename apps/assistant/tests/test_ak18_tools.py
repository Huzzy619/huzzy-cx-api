"""The AK18 read tools: who gets them, organisation scoping, and that
secrets never reach the model."""

import pytest

from apps.assistant.tools import registry
from apps.assistant.tools.spec import ToolContext
from apps.billing.models import CreditLedgerEntry, OrgCreditWallet
from apps.common.permissions import permissions_for_role
from apps.common.security import SecurityContext
from apps.identity.models import OrganisationMembership
from apps.messaging.models import MessagingChannel
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

Role = OrganisationMembership.Role

NEW_TOOLS = {
    "messaging_channels",
    "support_cases",
    "support_case",
    "security_audit",
    "subscription_plan",
    "credit_history",
    "campaign_funnel",
}


def _principal(member) -> SecurityContext:
    return SecurityContext(
        user_id=str(member.user_id),
        organisation_id=str(member.organisation_id),
        membership_id=str(member.id),
        role=member.role,
        scopes=list(permissions_for_role(member.role)),
    )


async def _run(member, name: str, **args):
    spec = registry.get(name)
    assert spec is not None
    principal = _principal(member)
    scope = spec.scope_for(principal)
    assert scope is not None, f"{member.role} can't use {name}"

    return await spec.function(
        ToolContext(principal, scope, "Africa/Lagos"),
        spec.args_model.model_validate(args),
    )


def _offered(role) -> set[str]:
    principal = SecurityContext(
        user_id="u",
        organisation_id="o",
        membership_id="m",
        role=role,
        scopes=list(permissions_for_role(role)),
    )
    return set(registry.permitted(principal)) & NEW_TOOLS


def test_each_role_gets_only_the_tools_its_pages_allow():
    # Billing and audit follow their pages; an agent sees cases but no money.
    agent = _offered(Role.AGENT)
    assert {"support_cases", "support_case"} <= agent
    assert not {"subscription_plan", "credit_history", "security_audit"} & agent

    finance = _offered(Role.FINANCE_APPROVER)
    assert {"subscription_plan", "credit_history", "security_audit"} <= finance
    assert not {"messaging_channels", "support_cases"} & finance

    owner = _offered(Role.OWNER)
    assert NEW_TOOLS <= owner


async def test_channels_never_show_addresses_tokens_or_secrets():
    owner = await factories.MembershipFactory.create(role=Role.OWNER)
    centre = await factories.ContactCentreFactory.create(
        organisation=owner.organisation
    )
    await MessagingChannel.objects.acreate(
        organisation_id=owner.organisation_id,
        contact_centre=centre,
        name="Support line",
        channel_type=MessagingChannel.ChannelType.WHATSAPP,
        provider_type=MessagingChannel.ProviderType.GENERIC_WEBHOOK,
        outbound_url="https://example.test/hook?token=abc123",
        webhook_verify_token="verify-me",
        signing_secret_vault_ref="vault://shh-signing",
    )

    result = await _run(owner, "messaging_channels")

    assert [row["name"] for row in result["items"]] == ["Support line"]
    assert result["items"][0]["answered_by"] == "the team only, no published agent"
    text = str(result)
    for secret in ("abc123", "verify-me", "shh-signing", "example.test"):
        assert secret not in text

    assert "webhook_url" not in text and "webhook_verify" not in text


async def test_support_cases_stay_inside_the_organisation():
    mine = await factories.MembershipFactory.create(role=Role.SUPERVISOR)
    other = await factories.MembershipFactory.create(role=Role.SUPERVISOR)
    await factories.SupportCaseFactory.create(
        organisation=mine.organisation, subject="Mine"
    )
    theirs = await factories.SupportCaseFactory.create(
        organisation=other.organisation, subject="Theirs"
    )

    listed = await _run(mine, "support_cases")
    assert [row["subject"] for row in listed["items"]] == ["Mine"]

    with pytest.raises(Exception) as caught:  # noqa: PT011
        await _run(mine, "support_case", case_id=str(theirs.id))

    assert "not found" in str(caught.value).lower()


async def test_support_cases_can_be_filtered_by_state():
    member = await factories.MembershipFactory.create(role=Role.SUPERVISOR)
    await factories.SupportCaseFactory.create(
        organisation=member.organisation, subject="Open one", status="open"
    )
    await factories.SupportCaseFactory.create(
        organisation=member.organisation, subject="Closed one", status="closed"
    )

    result = await _run(member, "support_cases", status="closed")

    assert [row["subject"] for row in result["items"]] == ["Closed one"]


async def test_credit_history_lists_this_organisations_movements_only():
    owner = await factories.MembershipFactory.create(role=Role.OWNER)
    other = await factories.MembershipFactory.create(role=Role.OWNER)
    for member, delta, key in ((owner, 500, "mine"), (other, 900, "theirs")):
        await OrgCreditWallet.objects.acreate(
            organisation_id=member.organisation_id, balance=delta
        )
        await CreditLedgerEntry.objects.acreate(
            organisation_id=member.organisation_id,
            delta=delta,
            balance_after=delta,
            reason=CreditLedgerEntry.Reason.TOP_UP,
            idempotency_key=key,
        )

    result = await _run(owner, "credit_history")

    assert [row["credits"] for row in result["items"]] == [500]
    debits = await _run(owner, "credit_history", direction="debit")
    assert debits["items"] == []
