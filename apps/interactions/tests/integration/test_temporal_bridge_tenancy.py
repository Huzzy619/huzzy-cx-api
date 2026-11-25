"""The operator bridge must refuse workflow ids that belong to another organisation.

Regression: `_resolve` used `if not Model.objects.filter(...).aexists():` without `await`. A coroutine
is always truthy, so the organisation check never ran and an authenticated user could signal another
tenant's workflow (including `approval.granted` on a high-risk action) by knowing its id.
"""

from decimal import Decimal
from uuid import uuid4

import pytest
from asgiref.sync import sync_to_async

from apps.actions.models import ActionRequest
from apps.actions.services.policy import ensure_refund_definition, snapshot_for
from apps.common.exceptions import NotFoundError
from apps.interactions.services.temporal_bridge import _resolve
from testkit import factories

pytestmark = pytest.mark.integration


async def _approval_request(organisation, interaction):
    definition = await sync_to_async(ensure_refund_definition)(organisation)
    return await ActionRequest.objects.acreate(
        organisation=organisation,
        interaction=interaction,
        definition=definition,
        amount=Decimal("1000.00"),
        currency="NGN",
        correlation_id=uuid4(),
        policy_snapshot=snapshot_for(definition, Decimal("1000.00")),
    )


@pytest.mark.parametrize("prefix", ["postcall", "digital"])
async def test_interaction_workflows_are_scoped_to_the_organisation(
    db, organisation, interaction, prefix
):
    other = await factories.OrganisationFactory.create()
    workflow_id = f"{prefix}:{interaction.id}"

    assert await _resolve(workflow_id=workflow_id, organisation_id=organisation.id) == prefix
    with pytest.raises(NotFoundError):
        await _resolve(workflow_id=workflow_id, organisation_id=other.id)


async def test_approval_workflows_are_scoped_to_the_organisation(
    db, organisation, interaction
):
    other = await factories.OrganisationFactory.create()
    request = await _approval_request(organisation, interaction)
    workflow_id = f"hra:{request.id}"

    assert await _resolve(workflow_id=workflow_id, organisation_id=organisation.id) == "hra"
    with pytest.raises(NotFoundError):
        await _resolve(workflow_id=workflow_id, organisation_id=other.id)


async def test_unknown_ids_are_not_found(db, organisation):
    for workflow_id in (f"hra:{uuid4()}", f"postcall:{uuid4()}", "hra:not-a-uuid", "nonsense"):
        with pytest.raises(NotFoundError):
            await _resolve(workflow_id=workflow_id, organisation_id=organisation.id)
