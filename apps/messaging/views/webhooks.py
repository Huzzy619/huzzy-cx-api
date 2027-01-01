"""Public messaging webhooks (separate from telephony WhatsApp voice)."""

from uuid import UUID

from django.http import HttpResponse
from ninja import Router
from ninja.errors import HttpError

from apps.common.exceptions import KoraError
from apps.messaging.services.conversation import ingest

router = Router(tags=["messaging-webhooks"])


@router.get("/{channel_id}", auth=None)
async def verify_messaging_webhook(request, channel_id: UUID):
    """Answer the messaging provider's check that this address is ours, by returning
    its challenge.

    Used by: Meta or a generic messaging provider, when the webhook is saved.
    """

    params = request.GET

    try:
        challenge = await ingest.verify_webhook(
            channel_id=channel_id,
            mode=str(params.get("hub.mode") or params.get("mode") or ""),
            token=str(
                params.get("hub.verify_token")
                or params.get("verify_token")
                or params.get("token")
                or ""
            ),
            challenge=str(params.get("hub.challenge") or params.get("challenge") or ""),
        )
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc

    return HttpResponse(challenge, content_type="text/plain")


@router.post("/{channel_id}", response={200: dict}, auth=None)
async def receive_messaging_webhook(request, channel_id: UUID):
    """Receive customer messages and delivery receipts for one messaging channel.

    Used by: Meta or a generic messaging provider. The channel is set up in Settings
    > Messaging.
    """

    try:
        result = await ingest.handle_webhook(
            channel_id=channel_id,
            headers=dict(request.headers),
            body=request.body,
        )
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc

    return result
