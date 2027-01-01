"""Telephony webhook routes."""

import json

from ninja import Router
from ninja.errors import HttpError

from apps.common.exceptions import KoraError
from apps.telephony.registry import get_telephony_adapter, is_supported_provider
from apps.telephony.services.ingress.ingest import (
    IngestLiveKitWebhookService,
    IngestProviderEventsService,
)

router = Router(tags=["telephony-webhooks"])


@router.post("/{provider}", response={200: dict}, auth=None)
async def receive_provider_webhook(request, provider: str):
    """Receive call and recording events from a telephony provider.

    The provider's signature is checked before anything is read.

    Used by: telephony providers, never an app.
    """

    if not is_supported_provider(provider):
        raise HttpError(404, "Unknown provider.")

    adapter = get_telephony_adapter(provider)
    body = request.body
    headers = dict(request.headers)

    if not adapter.verify_webhook(headers=headers, body=body):
        raise HttpError(401, "Invalid webhook signature.")

    if provider in {"livekit", "livekit-cloud"}:
        await _observe_desk_agent(body)

    try:
        events = adapter.parse_webhook(headers=headers, body=body)
    except (ValueError, json.JSONDecodeError, KeyError) as exc:
        raise HttpError(400, "Invalid webhook payload.") from exc

    service = (
        IngestLiveKitWebhookService(events=events)
        if provider in {"livekit", "livekit-cloud"}
        else IngestProviderEventsService(events=events)
    )

    try:
        summary = await service.process()
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc

    return {"accepted": summary.accepted, "duplicates": summary.duplicates}


async def _observe_desk_agent(body: bytes) -> None:
    """A desk agent joining or leaving a call room (rejoin grace, M07).

    Never fails the webhook.
    """

    import logging

    from apps.routing import calls

    try:
        payload = json.loads(body)
        event = payload.get("event")
        if event not in {"participant_joined", "participant_left"}:
            return

        participant = payload.get("participant") or {}
        identity = str(participant.get("identity") or "")
        reason = str(participant.get("disconnectReason") or "")
        room_name = str((payload.get("room") or {}).get("name") or "")
        if not room_name or not identity.startswith(calls.DESK_PREFIX):
            return

        if event == "participant_joined":
            await calls.on_agent_joined(room_name, identity)
        else:
            await calls.on_agent_left(room_name, identity, reason)
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).exception("Desk agent webhook handling failed")
