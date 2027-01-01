"""End the media of a call.

Leaving a room does not disconnect the other side: a phone caller would sit in
silence. Deleting the room does. WhatsApp also has a leg at Meta, which only
the connector can close, using the tenant's access token.
"""

import logging

from apps.interactions.models import Interaction
from apps.telephony.services.livekit.media_plane import CLOUD, media_plane
from apps.voice_agents.models import VoiceSession

logger = logging.getLogger(__name__)


async def whatsapp_access_token(interaction: Interaction) -> str:
    from apps.telephony.models import WhatsAppVoiceConnection
    from apps.telephony.services.whatsapp import access_token

    row = await WhatsAppVoiceConnection.objects.filter(
        organisation_id=interaction.organisation_id,
        channel_connection_id=interaction.channel_connection_id,
    ).afirst()
    if row is None:
        return ""

    return await access_token(row)


async def hang_up_call(session: VoiceSession) -> dict:
    """End the call for everyone.

    A WhatsApp call is ended at Meta first, since deleting the room does not hang
    up the phone. The room is deleted even if that fails. A room that is already
    gone is fine.
    """

    if not session.room_name:
        return {"hung_up": False, "error": "no_room"}

    control = media_plane(session.media_plane).control()
    if control is None:
        return {"hung_up": False, "error": "livekit_unconfigured"}

    errors: list[str] = []
    interaction = await Interaction.objects.aget(pk=session.interaction_id)
    if (
        session.media_plane == CLOUD
        and interaction.channel == Interaction.Channel.WHATSAPP
    ):
        try:
            await control.disconnect_whatsapp_call(
                whatsapp_call_id=interaction.provider_call_id,
                whatsapp_api_key=await whatsapp_access_token(interaction),
                user_initiated=False,
            )
        except Exception as exc:  # noqa: BLE001 - still close the room
            logger.exception("WhatsApp disconnect failed for session %s", session.pk)
            errors.append(f"whatsapp: {type(exc).__name__}")

    try:
        await control.delete_room(session.room_name)
    except Exception as exc:  # noqa: BLE001
        # A room that is already gone is a finished call.
        if getattr(exc, "code", "") != "not_found":
            logger.exception("Could not delete room for session %s", session.pk)
            errors.append(f"room: {type(exc).__name__}")

    if errors:
        detail = "; ".join(errors)
        await VoiceSession.objects.filter(pk=session.pk).aupdate(
            hook_error=f"hang-up failed: {detail}"[:2000]
        )
        return {"hung_up": False, "error": detail}

    return {"hung_up": True}
