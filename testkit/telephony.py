"""A telephony adapter for tests that exercise the dialling engine."""

import uuid

from apps.telephony.ports import OutboundCallResult


class AcceptingDialAdapter:
    """Accepts every dial. Tests then drive the outcome with provider events."""

    async def place_call(self, *, connection, target_number, metadata=None):
        return OutboundCallResult(
            status="accepted",
            provider_call_id=f"outbound-{uuid.uuid4().hex}",
            provider_connection_id=connection.provider_account_id,
            target_number=target_number,
        )

    async def cancel_call(self, *, connection, provider_call_id, reason=""):
        return OutboundCallResult(status="accepted", provider_call_id=provider_call_id)
