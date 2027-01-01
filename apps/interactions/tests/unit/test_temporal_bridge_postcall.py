"""Postcall bridge rejects signals/updates; query status remains allowed."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from apps.common.exceptions import ValidationError
from apps.interactions.services import temporal_bridge

pytestmark = pytest.mark.unit


async def test_postcall_signal_rejected():
    with (
        patch.object(
            temporal_bridge, "_resolve", new=AsyncMock(return_value="postcall")
        ),
        patch.object(temporal_bridge, "_handle", new=AsyncMock()) as handle,
    ):
        with pytest.raises(ValidationError, match="Signal is not allowed"):
            await temporal_bridge.signal_workflow(
                workflow_id=f"postcall:{uuid4()}",
                name="approval.granted",
                organisation_id=uuid4(),
                payload={},
            )

    handle.assert_not_called()


async def test_postcall_update_rejected():
    with (
        patch.object(
            temporal_bridge, "_resolve", new=AsyncMock(return_value="postcall")
        ),
        patch.object(temporal_bridge, "_handle", new=AsyncMock()) as handle,
    ):
        with pytest.raises(ValidationError, match="Update is not allowed"):
            await temporal_bridge.update_workflow(
                workflow_id=f"postcall:{uuid4()}",
                name="note",
                organisation_id=uuid4(),
                text="hello",
            )

    handle.assert_not_called()


async def test_postcall_status_query_allowed():
    query = AsyncMock(return_value="deep_and_qa")
    handle = MagicMock()
    handle.query = query
    with (
        patch.object(
            temporal_bridge, "_resolve", new=AsyncMock(return_value="postcall")
        ),
        patch.object(temporal_bridge, "_handle", new=AsyncMock(return_value=handle)),
    ):
        result = await temporal_bridge.query_workflow(
            workflow_id=f"postcall:{uuid4()}",
            name="status",
            organisation_id=uuid4(),
        )

    assert result["status"] == "deep_and_qa"
    query.assert_awaited_once_with("status")
