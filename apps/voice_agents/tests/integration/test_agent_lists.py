"""The agent lists take the same number of queries for any number of agents."""

import pytest
from asgiref.sync import async_to_sync
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.voice_agents.models import VoiceAgent, VoiceAgentVersion
from apps.voice_agents.repositories.voice_agent import (
    voice_agent_repository,
    voice_agent_version_repository,
)
from apps.voice_agents.services.control import ListVoiceAgentsService
from apps.voice_agents.services.studio import drafts as studio
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


async def _agents(count):
    organisation = await factories.OrganisationFactory.create()
    centre = await factories.ContactCentreFactory.create(organisation=organisation)
    Status = VoiceAgentVersion.Status
    kinds = (
        [],
        [Status.DRAFT],
        [Status.PUBLISHED],
        [Status.PUBLISHED, Status.DRAFT, Status.DRAFT],
        [Status.ARCHIVED],
    )
    for n in range(count):
        agent = await VoiceAgent.objects.acreate(
            organisation=organisation, contact_centre=centre, name=f"Agent {n:02}"
        )
        for number, status in enumerate(kinds[n % len(kinds)], start=1):
            version = await VoiceAgentVersion.objects.acreate(
                voice_agent=agent,
                version=number,
                status=status,
                config={"greeting": f"Hello {number}"},
            )
            if status == Status.PUBLISHED:
                agent.active_version = version
                await agent.asave(update_fields=["active_version"])

    return organisation


async def _latest_one_by_one(organisation_id):
    agents = await voice_agent_repository.for_organisation(organisation_id)
    return [
        await voice_agent_version_repository.latest_for_agent(agent) for agent in agents
    ]


def test_lists_do_not_query_per_agent():
    organisation = async_to_sync(_agents)(10)
    service = ListVoiceAgentsService(organisation_id=organisation.id)

    with CaptureQueriesContext(connection) as queries:
        listed = async_to_sync(service.process)()

    assert len(queries) == 3
    expected = async_to_sync(_latest_one_by_one)(organisation.id)
    assert [a.latest_version_id for a in listed] == [v and v.id for v in expected]

    with CaptureQueriesContext(connection) as queries:
        overview = async_to_sync(studio.agents_overview)(
            organisation_id=organisation.id
        )

    assert len(queries) <= 7  # five kinds of record, and the transaction

    assert [(row["live_version"], row["has_draft"]) for row in overview[:5]] == [
        (None, False),
        (None, True),
        (1, False),
        (1, True),
        (None, False),
    ]

    assert overview[3]["changes_ahead"] == 1
    assert {row["suite_status"] for row in overview} == {"never_run"}
