"""AK02 tools against the database: own-records scoping, tenant isolation,
redaction of real rows, and a tool call through the graph."""

import json
from datetime import timedelta
from io import StringIO
from types import SimpleNamespace
from uuid import UUID

import pytest
from django.core.management import call_command
from django.utils import timezone
from langchain_core.messages import AIMessage

from apps.assistant.agent import make_agent
from apps.assistant.run_context import RunContext, set_current_run
from apps.assistant.tests.fakes import (
    ScriptedModel,
    collect,
    run_input,
    scripted_graph,
    tool_call,
)
from apps.assistant.tools import registry
from apps.assistant.tools.redaction import redact_result
from apps.assistant.tools.spec import ToolContext
from apps.common.permissions import permissions_for_role
from apps.common.security import SecurityContext
from apps.identity.models import OrganisationMembership
from apps.interactions.models import Interaction, InteractionAssignment
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

Role = OrganisationMembership.Role


def principal_for(membership) -> SecurityContext:
    return SecurityContext(
        user_id=str(membership.user_id),
        organisation_id=str(membership.organisation_id),
        membership_id=str(membership.id),
        role=membership.role,
        scopes=list(permissions_for_role(membership.role)),
    )


async def use(principal: SecurityContext, tool: str, **args):
    """Run a tool as the runner does, minus the events: scope, args,
    redaction."""

    item = registry.permitted(principal).get(tool)
    if item is None:
        raise LookupError(f"{tool} is hidden from {principal.role}")

    context = ToolContext(principal, item.scope, "UTC")
    data = await item.spec.function(context, item.spec.args_model.model_validate(args))

    return redact_result(data).value


async def _organisation():
    """An organisation with a team of two agents, a supervisor, a queue and
    three finished calls: one taken by each agent, one the AI resolved."""

    organisation = await factories.OrganisationFactory.create()
    team = await factories.TeamFactory.create(organisation=organisation)
    queue = await factories.QueueFactory.create(organisation=organisation)

    async def agent(name):
        user = await factories.UserFactory.create(full_name=name)
        return await factories.AgentProfileFactory.create(
            organisation=organisation, user=user, team=team
        )

    ada, tunde = await agent("Ada Obi"), await agent("Tunde Bello")
    supervisor = await factories.MembershipFactory.create(
        organisation=organisation, role=Role.SUPERVISOR
    )
    customer = await factories.CustomerFactory.create(
        organisation=organisation, display_name="Chidi Customer"
    )
    started = timezone.now() - timedelta(hours=1)

    async def call(taken_by=None):
        interaction = await factories.InteractionFactory.create(
            organisation=organisation,
            queue=queue,
            customer=customer,
            status=Interaction.Status.COMPLETED,
            started_at=started,
            answered_at=started + timedelta(seconds=5),
            ended_at=started + timedelta(minutes=3),
            from_number="+2348031234567",
        )

        if taken_by is not None:
            await InteractionAssignment.objects.acreate(
                interaction=interaction,
                agent=taken_by,
                queue=queue,
                status=InteractionAssignment.Status.ENDED,
            )

        return interaction

    return SimpleNamespace(
        organisation=organisation,
        team=team,
        queue=queue,
        ada=ada,
        tunde=tunde,
        supervisor=supervisor,
        ada_call=await call(ada),
        tunde_call=await call(tunde),
        ai_call=await call(),
        voice_agent=await factories.VoiceAgentFactory.create(organisation=organisation),
    )


async def _member(profile):
    return await OrganisationMembership.objects.aget(pk=profile.membership_id)


async def test_an_agent_gets_their_own_figures_and_a_supervisor_the_organisations():
    world = await _organisation()
    ada = principal_for(await _member(world.ada))
    supervisor = principal_for(world.supervisor)

    own = await use(ada, "analytics_summary", period="last_7_days")
    everyone = await use(supervisor, "analytics_summary", period="last_7_days")

    assert own["current"]["conversations"] == 1
    assert everyone["current"]["conversations"] == 3


async def test_simulations_are_counted_only_when_asked_for():
    world = await _organisation()
    started = timezone.now() - timedelta(hours=1)
    await factories.InteractionFactory.create(
        organisation=world.organisation,
        status=Interaction.Status.COMPLETED,
        started_at=started,
        ended_at=started + timedelta(minutes=2),
        is_simulation=True,
    )

    supervisor = principal_for(world.supervisor)

    real = await use(supervisor, "analytics_summary", period="last_7_days")
    with_tests = await use(
        supervisor, "analytics_summary", period="last_7_days", include_simulations=True
    )

    assert real["current"]["conversations"] == 3
    assert with_tests["current"]["conversations"] == 4


async def test_the_supervisor_figure_matches_the_analytics_endpoint():
    from apps.interactions.analytics import metrics

    world = await _organisation()
    result = await use(principal_for(world.supervisor), "analytics_summary")
    frm = result["from"]
    to = result["to"]

    from datetime import datetime

    direct = await metrics.summary(
        world.organisation.id, datetime.fromisoformat(frm), datetime.fromisoformat(to)
    )
    assert result["current"] == direct


async def test_an_agent_finds_and_opens_only_conversations_they_took():
    world = await _organisation()
    ada = principal_for(await _member(world.ada))

    found = await use(ada, "search_interactions", period="last_7_days")
    assert [row["id"] for row in found["items"]] == [str(world.ada_call.id)]

    opened = await use(ada, "get_interaction", interaction_id=world.ada_call.id)
    assert opened["id"] == str(world.ada_call.id)

    with pytest.raises(Exception, match="not found"):
        await use(ada, "get_interaction", interaction_id=world.tunde_call.id)

    with pytest.raises(LookupError):
        await use(ada, "get_transcript", interaction_id=world.ada_call.id)


async def test_an_agent_sees_their_own_team_and_themselves_only():
    world = await _organisation()
    ada = principal_for(await _member(world.ada))
    other_team = await factories.TeamFactory.create(organisation=world.organisation)

    roster = await use(ada, "team_roster")
    assert {row["name"] for row in roster["items"]} == {"Ada Obi", "Tunde Bello"}
    teams = await use(ada, "list_teams")
    assert [row["id"] for row in teams["items"]] == [str(world.team.id)]

    with pytest.raises(Exception, match="not found"):
        await use(ada, "team_roster", team_id=other_team.id)

    with pytest.raises(Exception, match="not found"):
        await use(ada, "agent_profile", agent_id=world.tunde.id)

    assert (await use(ada, "agent_profile"))["name"] == "Ada Obi"

    supervisor = principal_for(world.supervisor)
    tunde = await use(supervisor, "agent_profile", agent_id=world.tunde.id)
    assert tunde["name"] == "Tunde Bello"


async def test_phone_numbers_in_real_rows_are_masked():
    world = await _organisation()
    row = await use(
        principal_for(world.supervisor),
        "get_interaction",
        interaction_id=world.ai_call.id,
    )

    assert "8031234567" not in json.dumps(row, default=str)
    assert row["customer"] == "Chidi Customer"


async def test_no_tool_reaches_another_organisations_records():
    """ASK-QA-10: every tool, run by organisation A's supervisor with
    organisation B's ids, returns nothing of B's."""

    mine = await _organisation()
    theirs = await _organisation()
    principal = principal_for(mine.supervisor)

    ids = {
        "interaction_id": theirs.ada_call.id,
        "queue_id": theirs.queue.id,
        "team_id": theirs.team.id,
        "agent_id": theirs.ada.id,
        "voice_agent_id": theirs.voice_agent.id,
    }

    secrets = {str(value) for value in ids.values()} | {
        str(theirs.tunde.id),
        str(theirs.tunde_call.id),
        str(theirs.ai_call.id),
        theirs.queue.name,
        theirs.team.name,
    }
    for name, item in registry.permitted(principal).items():
        fields = item.spec.args_model.model_fields
        args = {field: value for field, value in ids.items() if field in fields}

        if "name" in fields:
            args["name"] = theirs.queue.name[:6]

        try:
            result = await use(principal, name, **args)
        except Exception as error:
            assert (
                "not found" in str(error).lower()
                or isinstance(error, LookupError | ValueError)
                or error.__class__.__name__ in {"Http404", "ValidationError"}
            ), (
                name,
                error,
            )
            continue

        text = json.dumps(result, default=str)
        leaked = [secret for secret in secrets if secret in text]
        assert not leaked, (name, leaked)


async def test_a_tool_call_through_the_graph_runs_reports_status_and_is_logged():
    world = await _organisation()

    model = ScriptedModel(
        responses=[
            tool_call("analytics_summary", {"period": "last_7_days"}),
            AIMessage(content="You had 3 conversations in the last 7 days."),
        ],
        calls=[],
    )

    agent = make_agent(scripted_graph(model))
    run = RunContext(principal_for(world.supervisor))
    set_current_run(run)

    try:
        events = await collect(agent.clone(), run_input("how many conversations?"))
    finally:
        set_current_run(None)

    statuses = [
        event.value["status"]
        for event in events
        if event.type == "CUSTOM" and event.name == "kora.tool_status"
    ]

    assert statuses == ["running", "done"]

    bound = {
        tool["function"]["name"]
        for tool in model.bound_tools
        if isinstance(tool, dict) and "function" in tool
    }

    assert "analytics_summary" in bound
    [entry] = run.tool_calls
    assert entry["tool"] == "analytics_summary"
    assert entry["status"] == "ok"
    assert entry["scope"] == "organisation"
    assert run.ungrounded is False


async def test_a_hidden_tool_cannot_be_called_even_if_the_model_names_it():
    world = await _organisation()
    model = ScriptedModel(
        responses=[
            tool_call("get_transcript", {"interaction_id": str(world.ada_call.id)}),
            AIMessage(content="I can't read transcripts."),
        ],
        calls=[],
    )

    agent = make_agent(scripted_graph(model))
    run = RunContext(principal_for(await _member(world.ada)))
    set_current_run(run)

    try:
        await collect(agent.clone(), run_input("read me the transcript"))
    finally:
        set_current_run(None)

    names = {
        tool["function"]["name"]
        for tool in model.bound_tools
        if isinstance(tool, dict) and "function" in tool
    }

    assert "get_transcript" not in names
    assert run.tool_calls == []
    tool_result = model.calls[-1][-1]
    assert "get_transcript was not run" in str(tool_result.content)


def test_the_coverage_report_finds_no_tool_laxer_than_its_route():
    out = StringIO()
    call_command("assistant_tool_coverage", stdout=out)
    assert "analytics_summary" in out.getvalue()
    assert "mismatch" not in out.getvalue()


def test_ids_in_tool_arguments_are_uuids():
    for spec in registry.all_tools():
        for name, field in spec.args_model.model_fields.items():
            if name.endswith("_id"):
                assert UUID in (
                    field.annotation,
                    *getattr(field.annotation, "__args__", ()),
                ), (
                    spec.name,
                    name,
                )
