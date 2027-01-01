"""Breadth and saved answers (AK09).

New tools reach only the roles their routes allow; a prompt change is only
ever a draft; a top-up always waits for finance; a saved answer runs again
as its viewer, with relative periods kept relative.
"""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.actions.models import ActionRequest
from apps.assistant.models import (
    AssistantMessage,
    AssistantPlan,
    AssistantThread,
    PlanStep,
    SavedAnswer,
)
from apps.assistant.plans import decisions, drafting, execution
from apps.assistant.tools import registry
from apps.assistant.tools.spec import ToolContext
from apps.audit.models import AuditEvent
from apps.billing.models import CreditLedgerEntry, OrgCreditWallet
from apps.common.permissions import permissions_for_role
from apps.common.security import SecurityContext
from apps.identity.models import OrganisationMembership
from apps.voice_agents.models import VoiceAgent, VoiceAgentVersion
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

Role = OrganisationMembership.Role


def _principal(member) -> SecurityContext:
    return SecurityContext(
        user_id=str(member.user_id),
        organisation_id=str(member.organisation_id),
        membership_id=str(member.id),
        role=member.role,
        scopes=list(permissions_for_role(member.role)),
    )


async def _client(member) -> AuthenticatedTestAsyncClient:
    token = await aissue_hs256_token(
        subject=str(member.user_id),
        organisation_id=str(member.organisation_id),
        membership_id=str(member.id),
        role=member.role,
    )
    return AuthenticatedTestAsyncClient(token=token)


def _url(member, path: str) -> str:
    return f"/api/v1/{member.organisation_id}/assistant{path}"


async def _run_tool(member, name: str, **args):
    spec = registry.get(name)
    assert spec is not None
    principal = _principal(member)
    scope = spec.scope_for(principal)
    assert scope is not None, f"{member.role} can't use {name}"

    return await spec.function(
        ToolContext(principal, scope, "Africa/Lagos"),
        spec.args_model.model_validate(args),
    )


# Who gets which tool ------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "allowed"),
    [
        (Role.OWNER, True),
        (Role.FINANCE_APPROVER, True),
        (Role.ADMIN, False),
        (Role.SUPERVISOR, False),
    ],
)
def test_only_owners_and_finance_get_the_credit_forecast(role, allowed):
    principal = SecurityContext(
        user_id="u",
        organisation_id="o",
        membership_id="m",
        role=role,
        scopes=list(permissions_for_role(role)),
    )

    spec = registry.get("credit_forecast")
    assert spec is not None
    assert (spec.scope_for(principal) is not None) is allowed


def test_billing_and_audit_tools_follow_their_permissions():
    def tools(role) -> set[str]:
        principal = SecurityContext(
            user_id="u",
            organisation_id="o",
            membership_id="m",
            role=role,
            scopes=list(permissions_for_role(role)),
        )
        return set(registry.permitted(principal))

    agent = tools(Role.AGENT)
    assert {"my_notifications", "search_help"} <= agent
    assert not {"wallet_balance", "invoices", "audit_search", "request_top_up"} & agent
    supervisor = tools(Role.SUPERVISOR)
    assert {"audit_search", "list_campaigns", "list_voice_agents"} <= supervisor
    assert "wallet_balance" not in supervisor


async def test_the_forecast_shows_its_method_and_run_out_date():
    owner = await factories.MembershipFactory.create(role=Role.OWNER)
    await OrgCreditWallet.objects.acreate(
        organisation_id=owner.organisation_id, balance=1400
    )

    await CreditLedgerEntry.objects.acreate(
        organisation_id=owner.organisation_id,
        delta=-1400,
        balance_after=1400,
        reason=CreditLedgerEntry.Reason.CLOUD_SIM_SETTLE,
        idempotency_key="spent",
    )

    forecast = await _run_tool(owner, "credit_forecast")

    assert forecast["burn_per_day"] == 100.0
    assert forecast["days_left"] == 14
    assert forecast["run_out_date"] == (
        (timezone.now() + timedelta(days=14)).date().isoformat()
    )
    assert "last 14 days" in forecast["method"]


async def test_help_points_at_the_page_to_open():
    agent = await factories.MembershipFactory.create(role=Role.AGENT)

    found = await _run_tool(agent, "search_help", query="How do I top up credits?")

    assert found["items"][0]["path"] == "/app/settings/billing"


# Drafts never go live -------------------------------------------------------------


async def _owner_with_agent():
    owner = await factories.MembershipFactory.create(role=Role.OWNER)
    agent = await factories.VoiceAgentFactory.create(
        organisation_id=owner.organisation_id, name="Support"
    )
    live = await factories.VoiceAgentVersionFactory.create(
        voice_agent=agent,
        version=1,
        status=VoiceAgentVersion.Status.PUBLISHED,
        config={**(await _config()), "system_prompt": "Be kind."},
    )

    agent.active_version = live
    agent.status = VoiceAgent.Status.ACTIVE
    await agent.asave()
    thread = await AssistantThread.objects.acreate(
        organisation_id=owner.organisation_id, user_id=owner.user_id
    )

    return owner, agent, live, thread


async def _config() -> dict:
    from testkit.factories import DEFAULT_VOICE_CONFIG

    return dict(DEFAULT_VOICE_CONFIG)


async def _plan(member, thread, *calls) -> AssistantPlan:
    return await drafting.draft_plan(
        principal=_principal(member),
        thread_id=thread.id,
        timezone_name="Africa/Lagos",
        calls=[{"id": f"call_{i}", **call} for i, call in enumerate(calls)],
        rationale="Asked in Ask Kora.",
    )


async def test_a_prompt_change_is_saved_as_a_draft_and_never_published(
    monkeypatch,
):
    owner, agent, live, thread = await _owner_with_agent()

    async def refine(*, current_prompt, instruction):
        return {"system_prompt": f"{current_prompt} Offer a callback."}

    monkeypatch.setattr(
        "apps.voice_agents.services.studio.refine.refine_prompt", refine
    )

    plan = await _plan(
        owner,
        thread,
        {
            "name": "draft_voice_agent_prompt_change",
            "args": {
                "voice_agent_id": str(agent.id),
                "instruction": "Offer a callback before transferring",
            },
        },
    )

    [step] = [s async for s in PlanStep.objects.filter(plan=plan)]
    assert "not published" in step.preview["after"]

    await decisions.approve(plan.id, _principal(owner), plan.revision)
    await execution.execute_plan_inline(plan.id)

    await agent.arefresh_from_db()
    assert agent.active_version_id == live.id
    draft = await VoiceAgentVersion.objects.aget(
        voice_agent=agent, status=VoiceAgentVersion.Status.DRAFT
    )
    assert draft.config["system_prompt"] == "Be kind. Offer a callback."
    await live.arefresh_from_db()
    assert live.status == VoiceAgentVersion.Status.PUBLISHED
    step = await PlanStep.objects.aget(pk=step.pk)
    assert step.result["published"] is False


async def test_a_top_up_always_waits_for_finance():
    owner = await factories.MembershipFactory.create(role=Role.OWNER)
    thread = await AssistantThread.objects.acreate(
        organisation_id=owner.organisation_id, user_id=owner.user_id
    )

    plan = await _plan(
        owner, thread, {"name": "request_top_up", "args": {"credits": 5000}}
    )

    assert plan.needs_step_up is True
    [step] = [s async for s in PlanStep.objects.filter(plan=plan)]
    assert step.risk == PlanStep.Risk.HIGH

    from apps.assistant.plans import approvals

    request = await approvals.request_approval(plan, step)
    assert request is not None
    assert request.status == ActionRequest.Status.PENDING_APPROVAL
    assert request.policy_snapshot["roles"] == ["finance", "owner"]


# Saved answers ----------------------------------------------------------------------


async def _answer(member, recipe) -> AssistantMessage:
    thread = await AssistantThread.objects.acreate(
        organisation_id=member.organisation_id, user_id=member.user_id
    )
    await AssistantMessage.objects.acreate(
        thread=thread,
        message_id="q1",
        role=AssistantMessage.Role.USER,
        text="Who changed what this week?",
    )

    return await AssistantMessage.objects.acreate(
        thread=thread,
        message_id="a1",
        role=AssistantMessage.Role.ASSISTANT,
        text="Here's the audit log.",
        recipe=recipe,
    )


AUDIT_RECIPE = [
    {
        "tool": "audit_search",
        "args": {"period": "last_7_days"},
        "kind": "table",
        "title": "Audit log",
    }
]


async def _event(member, action: str) -> None:
    await AuditEvent.objects.acreate(
        organisation_id=member.organisation_id,
        actor_type=AuditEvent.ActorType.USER,
        actor_id=str(member.user_id),
        action=action,
        resource_type="queue",
        occurred_at=timezone.now(),
    )


async def test_a_saved_answer_runs_again_with_fresh_data():
    owner = await factories.MembershipFactory.create(role=Role.OWNER)
    await _answer(owner, AUDIT_RECIPE)
    client = await _client(owner)

    saved = await client.post(
        _url(owner, "/saved-answers"),
        json={"message_id": "a1", "visibility": "organisation"},
    )
    assert saved.status_code == 201, saved.content
    body = saved.json()
    assert body["title"] == "Who changed what this week?"
    row = await SavedAnswer.objects.aget(pk=body["id"])
    # The window stays relative: no dates are stored.
    assert row.recipe[0]["args"] == {"period": "last_7_days"}
    assert row.required_permissions == ["audit:read"]

    await _event(owner, "queue.updated")
    opened = (await client.get(_url(owner, f"/saved-answers/{body['id']}"))).json()

    [operation] = opened["a2ui"]
    table = operation["createSurface"]["dataModel"]["p0"]
    assert [r["action"] for r in table["rows"]] == ["queue.updated"]

    await _event(owner, "queue.archived")
    again = (await client.get(_url(owner, f"/saved-answers/{body['id']}"))).json()
    table = again["a2ui"][0]["createSurface"]["dataModel"]["p0"]
    assert len(table["rows"]) == 2


async def test_a_viewer_without_the_tools_permissions_cannot_open_it():
    owner = await factories.MembershipFactory.create(role=Role.OWNER)
    await _answer(owner, AUDIT_RECIPE)
    owner_client = await _client(owner)
    saved = (
        await owner_client.post(
            _url(owner, "/saved-answers"),
            json={"message_id": "a1", "visibility": "organisation"},
        )
    ).json()

    agent = await factories.MembershipFactory.create(
        organisation_id=owner.organisation_id, role=Role.AGENT
    )
    agent_client = await _client(agent)

    listed = (await agent_client.get(_url(agent, "/saved-answers"))).json()
    opened = await agent_client.get(_url(agent, f"/saved-answers/{saved['id']}"))
    deleted = await agent_client.delete(_url(agent, f"/saved-answers/{saved['id']}"))

    assert listed["items"] == []
    assert opened.status_code == 403
    assert deleted.status_code == 403


async def test_a_private_answer_is_not_visible_to_others():
    owner = await factories.MembershipFactory.create(role=Role.OWNER)
    await _answer(owner, AUDIT_RECIPE)
    owner_client = await _client(owner)
    saved = (
        await owner_client.post(
            _url(owner, "/saved-answers"), json={"message_id": "a1"}
        )
    ).json()

    admin = await factories.MembershipFactory.create(
        organisation_id=owner.organisation_id, role=Role.ADMIN
    )
    admin_client = await _client(admin)

    assert (await admin_client.get(_url(admin, "/saved-answers"))).json()["items"] == []
    opened = await admin_client.get(_url(admin, f"/saved-answers/{saved['id']}"))
    assert opened.status_code == 404


async def test_an_answer_with_no_surface_cannot_be_saved():
    owner = await factories.MembershipFactory.create(role=Role.OWNER)
    await _answer(owner, None)
    client = await _client(owner)

    response = await client.post(
        _url(owner, "/saved-answers"), json={"message_id": "a1"}
    )

    assert response.status_code == 400


async def test_the_billing_page_gets_ask_kora_credits_per_day():
    from apps.assistant.models import AssistantRun

    finance = await factories.MembershipFactory.create(role=Role.FINANCE_APPROVER)
    owner = await factories.MembershipFactory.create(
        organisation_id=finance.organisation_id, role=Role.OWNER
    )
    thread = await AssistantThread.objects.acreate(
        organisation_id=owner.organisation_id, user_id=owner.user_id
    )
    await AssistantRun.objects.acreate(
        organisation_id=owner.organisation_id,
        user_id=owner.user_id,
        thread=thread,
        credits=7,
    )

    client = await _client(finance)

    body = (await client.get(_url(finance, "/usage?days=7"))).json()

    assert len(body["days"]) == 7
    assert body["total"] == 7
    assert body["days"][-1]["credits"] == 7


async def test_the_recipe_is_kept_with_the_answer():
    from apps.assistant.graph import build_shown_with_recipe

    lookups = {
        "call-1": {
            "tool": "list_campaigns",
            "args": {"status": "running"},
            "data": {
                "items": [
                    {
                        "id": "c-1",
                        "name": "Renewals",
                        "status": "running",
                        "purpose": "service",
                        "created_at": None,
                    }
                ]
            },
        }
    }

    candidates = {"c1": {"call": "call-1", "kind": "table", "about": "campaigns"}}

    operations, _told, recipe = build_shown_with_recipe(
        {"parts": [{"candidate": "c1"}]}, lookups, candidates
    )

    assert operations

    assert recipe == [
        {
            "tool": "list_campaigns",
            "args": {"status": "running"},
            "kind": "table",
            "title": "Campaigns",
        }
    ]
