"""Exported scenarios are a file `lk agent simulate` can run."""

import pytest
import yaml

from apps.voice_agents.models import VoiceAgentScenarioGroup
from apps.voice_agents.services.testing.scenarios import (
    ensure_builtin_scenarios,
    export_scenarios_yaml,
)
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]


async def test_export_is_one_livekit_scenario_file(organisation, contact_centre):
    agent = await factories.VoiceAgentFactory.create(
        organisation=organisation, contact_centre=contact_centre, name="Support"
    )

    from asgiref.sync import sync_to_async

    await sync_to_async(ensure_builtin_scenarios)(voice_agent=agent)

    await VoiceAgentScenarioGroup.objects.acreate(
        organisation=organisation,
        voice_agent=agent,
        name="Refunds",
        scenarios=[
            {
                "id": "SCN_refund",
                "instructions": "Ask for a refund.",
                "agent_expectations": "Escalates.",
            }
        ],
    )

    document = yaml.safe_load(await export_scenarios_yaml(voice_agent=agent))

    assert set(document) == {"id", "name", "scenarios"}
    assert document["id"].startswith("SCNG_")
    assert document["name"] == "Support"
    ids = [row["id"] for row in document["scenarios"]]
    assert "SCN_refund" in ids and len(ids) == len(set(ids)) == 3

    for row in document["scenarios"]:
        assert row["label"] and row["instructions"] and row["agent_expectations"]
        # Tells the worker which agent a CLI simulation is for.
        assert row["userdata"] == {"kora": {"voice_agent_id": str(agent.id)}}


def test_there_is_no_in_app_simulation_runner():
    import importlib

    for name in (
        "apps.voice_agents.livekit_cloud",
        "apps.voice_agents.services.cloud_simulations",
    ):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(name)


async def test_a_cli_simulation_can_start_with_only_the_agent_id(
    organisation, contact_centre
):
    from apps.voice_agents.services.sessions.facade import (
        create_voice_agent_version,
        initialize_voice_session,
        publish_voice_agent_version,
    )

    agent = await factories.VoiceAgentFactory.create(
        organisation=organisation, contact_centre=contact_centre
    )
    version = await create_voice_agent_version(
        voice_agent=agent, config={"greeting": "Hi", "tools": []}
    )
    await publish_voice_agent_version(version=version)

    session = await initialize_voice_session(
        provider_connection_id="cli-simulation",
        provider_call_id="sim-room-1",
        room_name="sim-room-1",
        voice_agent_id=str(agent.id),
        simulation=True,
    )

    assert session.organisation_id == organisation.id
    assert session.interaction.is_simulation is True
