"""Public Meta webhooks for WhatsApp Business voice calls."""

from uuid import UUID

from django.http import HttpResponse
from ninja import Router
from ninja.errors import HttpError

from apps.common.exceptions import KoraError
from apps.telephony.services import whatsapp

router = Router(tags=["whatsapp-webhooks"])


@router.get("/{connection_id}", auth=None)
async def verify_whatsapp_webhook(request, connection_id: UUID):
    """Answer Meta's one-off check that this address is ours, by returning its
    challenge.

    Used by: Meta, when a WhatsApp calling webhook is saved.
    """

    params = request.GET

    try:
        challenge = await whatsapp.verify_webhook(
            connection_id=connection_id,
            mode=str(params.get("hub.mode") or ""),
            token=str(params.get("hub.verify_token") or ""),
            challenge=str(params.get("hub.challenge") or ""),
        )
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc

    return HttpResponse(challenge, content_type="text/plain")


@router.post("/{connection_id}", response={200: dict}, auth=None)
async def receive_whatsapp_webhook(request, connection_id: UUID):
    """Receive WhatsApp call events for one connected number.

    Used by: Meta. The number is set up in Settings > Telephony > WhatsApp.
    """

    try:
        result = await whatsapp.handle_webhook(
            connection_id=connection_id,
            headers=dict(request.headers),
            body=request.body,
        )
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc

    return result
