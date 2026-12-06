"""A job from `lk agent simulate` has no call, so the scenario names the agent."""

import pytest

from voice_worker.jobs.job_metadata import simulation_call_metadata


def test_scenario_userdata_picks_the_agent():
    metadata = simulation_call_metadata(
        {}, {"kora": {"voice_agent_id": "va-1"}}, room_name="sim-room"
    )
    assert metadata["voice_agent_id"] == "va-1"
    assert metadata["provider_connection_id"] == "cli-simulation"
    assert metadata["provider_call_id"] == "sim-room"
    assert metadata["simulation"] is True


def test_a_job_with_call_details_keeps_them():
    given = {"provider_connection_id": "sim-centre", "provider_call_id": "c"}
    assert simulation_call_metadata(given, {}, room_name="r") == given


@pytest.mark.parametrize("userdata", [{}, {"kora": {}}, {"kora": "nope"}])
def test_a_simulation_that_names_no_agent_says_how_to_fix_it(userdata):
    with pytest.raises(ValueError, match="userdata.kora.voice_agent_id"):
        simulation_call_metadata({}, userdata, room_name="r")
