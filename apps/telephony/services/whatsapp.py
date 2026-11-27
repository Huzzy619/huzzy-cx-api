"""WhatsApp Business voice via LiveKit Cloud Connector."""

import hashlib
import hmac
import json
import logging
import secrets
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.billing.models import CreditLedgerEntry
from apps.billing.services.credits import hold_credits, release_hold, settle_hold
from apps.billing.services.usage import emit_whatsapp_voice_usage
from apps.common.db import atomic_core
from apps.common.exceptions import (
    NotFoundError,
    PermissionDeniedError,
    ServiceUnavailableError,
    ValidationError,
)
from apps.common.outbox import write_outbox_event
from apps.common.tenancy import assert_same_organisation
from apps.contact_centres.models import ChannelConnection, ContactCentre
from apps.integrations.services.vault import aload_secret, store_secret
from apps.interactions.models import Interaction
from apps.interactions.services.events import DomainEventInput, apply_interaction_event
from apps.organisations.models import Organisation
from apps.telephony.models import WhatsAppVoiceConnection
from apps.telephony.services.capabilities import whatsapp_voice_settings_for
from apps.telephony.services.livekit_control import get_livekit_cloud_control
from apps.voice_agents.models import VoiceSession

logger = logging.getLogger(__name__)


async def list_connections(*, organisation_id: UUID) -> list[dict]:
    rows = (
        WhatsAppVoiceConnection.objects.filter(organisation_id=organisation_id)
        .select_related("organisation")
        .order_by("name")
    )
    return [_payload(row) async for row in rows]


async def connect_whatsapp(
    *,
    organisation_id: UUID,
    contact_centre_id: UUID,
    whatsapp_phone_number_id: str,
    access_token: str,
    name: str = "",
    display_e164: str = "",
    cloud_api_version: str = "26.0",
    voice_agent_name: str = "",
) -> dict:
    organisation = await _organisation(organisation_id)
    wa = whatsapp_voice_settings_for(organisation)
    if not wa["platform_enabled"]:
        raise ServiceUnavailableError(
            "WhatsApp voice is not available on this deployment."
        )
    if not wa["org_flag"]:
        raise ValidationError(
            "WhatsApp voice is not enabled for this workspace. "
            "Ask an admin to enable it."
        )

    centre = await _centre(organisation, contact_centre_id)
    phone_number_id = whatsapp_phone_number_id.strip()
    token = access_token.strip()
    if not phone_number_id or not token:
        raise ValidationError("whatsapp_phone_number_id and access_token are required.")

    display = display_e164.strip() or f"wa:{phone_number_id}"
    agent_name = (
        voice_agent_name.strip()
        or getattr(settings, "VOICE_AGENT_NAME", "")
        or "kora-voice-agent"
    )
    row = await _save_connection(
        organisation=organisation,
        centre=centre,
        phone_number_id=phone_number_id,
        access_token=token,
        display=display,
        label=(name or f"WhatsApp {display}").strip()[:120],
        cloud_api_version=cloud_api_version.strip() or "26.0",
        agent_name=agent_name,
    )
    payload = _payload(row)
    payload["webhook_url"] = _webhook_url(row.id)
    payload["webhook_verify_token"] = row.webhook_verify_token
    return payload


@atomic_core
def _save_connection(
    *,
    organisation: Organisation,
    centre: ContactCentre,
    phone_number_id: str,
    access_token: str,
    display: str,
    label: str,
    cloud_api_version: str,
    agent_name: str,
) -> WhatsAppVoiceConnection:
    existing = (
        WhatsAppVoiceConnection.objects.select_for_update()
        .filter(organisation=organisation, whatsapp_phone_number_id=phone_number_id)
        .first()
    )
    if (
        existing is not None
        and existing.status == WhatsAppVoiceConnection.Status.ACTIVE
    ):
        raise ValidationError("This WhatsApp phone number is already connected.")

    vault_ref = store_secret(
        organisation=organisation,
        payload={"access_token": access_token, "phone_number_id": phone_number_id},
    )
    connection = ChannelConnection.objects.create(
        organisation=organisation,
        contact_centre=centre,
        channel=ChannelConnection.Channel.WHATSAPP,
        provider="livekit_whatsapp",
        provider_account_id=phone_number_id,
        inbound_number=display[:32],
        credential_reference=vault_ref,
        status=ChannelConnection.Status.ACTIVE,
    )
    fields = {
        "contact_centre": centre,
        "name": label,
        "display_e164": display[:32],
        "cloud_api_version": cloud_api_version,
        "access_token_vault_ref": vault_ref,
        "webhook_verify_token": secrets.token_urlsafe(24),
        "voice_agent_name": agent_name,
        "channel_connection": connection,
        "status": WhatsAppVoiceConnection.Status.ACTIVE,
        "last_error": "",
    }
    if existing is not None:
        for key, value in fields.items():
            setattr(existing, key, value)
        existing.save()
        existing.organisation = organisation
        return existing
    try:
        with transaction.atomic():
            return WhatsAppVoiceConnection.objects.create(
                organisation=organisation,
                whatsapp_phone_number_id=phone_number_id,
                **fields,
            )
    except IntegrityError as exc:
        raise ValidationError(
            "This WhatsApp phone number is already connected."
        ) from exc


async def verify_webhook(
    *, connection_id: UUID, mode: str, token: str, challenge: str
) -> str:
    row = await WhatsAppVoiceConnection.objects.filter(pk=connection_id).afirst()
    if row is None:
        raise NotFoundError("WhatsApp voice connection not found.")
    if mode != "subscribe" or not token or token != row.webhook_verify_token:
        raise PermissionDeniedError("Webhook verification failed.")
    return challenge


async def handle_webhook(
    *,
    connection_id: UUID,
    headers: dict,
    body: bytes,
) -> dict:
    row = await (
        WhatsAppVoiceConnection.objects.select_related(
            "organisation",
            "contact_centre",
            "channel_connection",
        )
        .filter(pk=connection_id, status=WhatsAppVoiceConnection.Status.ACTIVE)
        .afirst()
    )
    if row is None:
        raise NotFoundError("WhatsApp voice connection not found.")

    _verify_signature(headers=headers, body=body)

    try:
        payload = json.loads(body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValidationError("Invalid WhatsApp webhook JSON.") from exc

    accepted = 0
    for call in _iter_calls(payload):
        event = str(call.get("event") or "").lower()
        if event == "connect":
            await _handle_connect(row=row, call=call)
            accepted += 1
        elif event in {"terminate", "disconnect"}:
            await _handle_terminate(row=row, call=call)
            accepted += 1
    return {"accepted": accepted}


async def _handle_connect(*, row: WhatsAppVoiceConnection, call: dict) -> None:
    call_id = str(call.get("id") or call.get("call_id") or "")
    session = call.get("session") or {}
    sdp = str(session.get("sdp") or "")
    sdp_type = str(session.get("sdp_type") or session.get("type") or "offer").lower()
    direction = str(call.get("direction") or "").lower()
    if not call_id or not sdp:
        raise ValidationError("WhatsApp connect webhook missing call id or SDP.")
    # An answer means a business-initiated call, which the platform never
    # places. Calls it did not place are not its to connect.
    if sdp_type == "answer" or direction == "business_initiated":
        logger.warning("Ignoring a business-initiated WhatsApp call %s", call_id)
        return

    control = get_livekit_cloud_control()
    if control is None:
        raise ServiceUnavailableError(
            "WhatsApp voice is not available on this deployment."
        )

    access_token_value = await access_token(row)
    room_name = f"wa-{call_id}"
    agent_name = row.voice_agent_name or settings.VOICE_AGENT_NAME

    connection = row.channel_connection
    if connection is None:
        raise ValidationError("WhatsApp connection is missing a channel link.")

    wa = whatsapp_voice_settings_for(row.organisation)
    hold = await hold_credits(
        organisation=row.organisation,
        amount=wa["credits_per_call"],
        idempotency_key=f"wa-hold-{call_id}",
        ref_type="whatsapp_voice_call",
        ref_id=call_id,
        reason=CreditLedgerEntry.Reason.WHATSAPP_VOICE_HOLD,
        insufficient_message=(
            "Insufficient credits for WhatsApp voice. Top up and try again."
        ),
    )

    interaction, voice_session = await _record_inbound_call(
        connection=connection,
        provider_call_id=call_id,
        from_number=str(call.get("from") or ""),
        to_number=str(call.get("to") or row.display_e164 or ""),
        room_name=room_name,
    )

    agent_metadata = {
        "provider_connection_id": connection.provider_account_id,
        "provider_call_id": call_id,
        "organisation_id": str(row.organisation_id),
        "interaction_id": str(interaction.id),
        "channel": "whatsapp",
        "room_name": room_name,
    }

    try:
        await control.accept_whatsapp_call(
            whatsapp_phone_number_id=row.whatsapp_phone_number_id,
            whatsapp_api_key=access_token_value,
            whatsapp_cloud_api_version=row.cloud_api_version or "26.0",
            whatsapp_call_id=call_id,
            sdp_type=sdp_type or "offer",
            sdp=sdp,
            room_name=room_name,
            agent_name=agent_name,
            agent_metadata=agent_metadata,
        )
    except Exception:
        await release_hold(
            organisation=row.organisation,
            hold=hold,
            idempotency_key=f"wa-release-{call_id}",
            reason=CreditLedgerEntry.Reason.WHATSAPP_VOICE_RELEASE,
        )
        raise

    await _attach_cloud_hooks(
        control=control,
        session=voice_session,
        interaction=interaction,
        room_name=room_name,
    )


@atomic_core
def _record_inbound_call(
    *,
    connection: ChannelConnection,
    provider_call_id: str,
    from_number: str,
    to_number: str,
    room_name: str,
) -> tuple[Interaction, VoiceSession]:
    interaction, _created = _get_or_create_interaction(
        connection=connection,
        provider_call_id=provider_call_id,
        from_number=from_number,
        to_number=to_number,
    )
    session = _get_or_create_session(interaction=interaction, room_name=room_name)
    return interaction, session


async def _handle_terminate(*, row: WhatsAppVoiceConnection, call: dict) -> None:
    call_id = str(call.get("id") or call.get("call_id") or "")
    if not call_id:
        return
    control = get_livekit_cloud_control()
    if control is not None:
        try:
            await control.disconnect_whatsapp_call(
                whatsapp_call_id=call_id,
                user_initiated=True,
            )
        except Exception:  # noqa: BLE001
            # LiveKit auto-cleans after 30s; do not fail the webhook.
            pass
    await _settle_terminated_call(row=row, call_id=call_id, call=call)
    await _finish_handed_off_call(row=row, call_id=call_id)


async def _finish_handed_off_call(
    *, row: WhatsAppVoiceConnection, call_id: str
) -> None:
    from apps.voice_agents.services.sessions import end_human_leg

    async for session in VoiceSession.objects.filter(
        organisation_id=row.organisation_id,
        interaction__provider_call_id=call_id,
        ai_leg_ended_at__isnull=False,
    ):
        await end_human_leg(session=session, reason="caller_left")


@atomic_core
def _settle_terminated_call(
    *, row: WhatsAppVoiceConnection, call_id: str, call: dict
) -> None:
    hold = CreditLedgerEntry.objects.filter(
        organisation_id=row.organisation_id,
        idempotency_key=f"wa-hold-{call_id}",
        reason=CreditLedgerEntry.Reason.WHATSAPP_VOICE_HOLD,
    ).first()
    if hold is not None:
        settle_hold.sync(
            organisation=row.organisation,
            hold=hold,
            idempotency_key=f"wa-settle-{call_id}",
            reason=CreditLedgerEntry.Reason.WHATSAPP_VOICE_SETTLE,
        )
        emit_whatsapp_voice_usage.sync(organisation=row.organisation, call_id=call_id)

    interaction = Interaction.objects.filter(
        provider_call_id=call_id,
        channel=Interaction.Channel.WHATSAPP,
        organisation_id=row.organisation_id,
    ).first()
    if interaction is None:
        return

    apply_interaction_event.sync(
        interaction_id=interaction.id,
        event=DomainEventInput(
            source="provider",
            source_scope=str(row.channel_connection_id or row.id),
            source_event_id=f"wa-terminate-{call_id}",
            event_type="call.ended",
            occurred_at=timezone.now(),
            payload=call,
            correlation_id=interaction.correlation_id,
        ),
    )
    session = (
        VoiceSession.objects.select_for_update()
        .filter(interaction=interaction)
        .exclude(status__in=[VoiceSession.Status.ENDED, VoiceSession.Status.FAILED])
        .first()
    )
    if session is not None:
        session.status = VoiceSession.Status.ENDED
        session.ended_at = timezone.now()
        session.save(update_fields=["status", "ended_at", "updated_at"])


async def _attach_cloud_hooks(
    *,
    control,
    session: VoiceSession,
    interaction: Interaction,
    room_name: str,
) -> None:
    errors: list[str] = []
    metadata = {
        "interaction_id": str(interaction.id),
        "correlation_id": str(interaction.correlation_id),
        "channel": "whatsapp",
        "provider_call_id": interaction.provider_call_id,
    }
    try:
        await control.set_room_metadata(room_name=room_name, metadata=metadata)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"metadata: {exc}")
    session.hook_error = " ".join(errors)[:2000]
    # The worker may already be recording: leave egress_id to the recording service.
    await VoiceSession.objects.filter(pk=session.pk).aupdate(
        hook_error=session.hook_error
    )


def _get_or_create_interaction(
    *,
    connection: ChannelConnection,
    provider_call_id: str,
    from_number: str,
    to_number: str,
) -> tuple[Interaction, bool]:
    existing = Interaction.objects.filter(
        channel_connection=connection,
        provider_call_id=provider_call_id,
    ).first()
    if existing is not None:
        return existing, False
    try:
        with transaction.atomic():
            interaction = Interaction.objects.create(
                organisation=connection.organisation,
                contact_centre=connection.contact_centre,
                channel_connection=connection,
                channel=Interaction.Channel.WHATSAPP,
                direction=Interaction.Direction.INBOUND,
                provider_call_id=provider_call_id,
                from_number=from_number,
                to_number=to_number or connection.inbound_number,
                status=Interaction.Status.INITIATED,
            )
            write_outbox_event(
                organisation=connection.organisation,
                aggregate_type="interaction",
                aggregate_id=interaction.id,
                event_type="interaction.initiated",
                payload={
                    "channel": interaction.channel,
                    "direction": interaction.direction,
                    "provider_call_id": provider_call_id,
                },
                correlation_id=interaction.correlation_id,
                causation_id=provider_call_id,
            )
            return interaction, True
    except IntegrityError:
        return (
            Interaction.objects.get(
                channel_connection=connection,
                provider_call_id=provider_call_id,
            ),
            False,
        )


def _get_or_create_session(
    *,
    interaction: Interaction,
    room_name: str,
) -> VoiceSession:
    existing = VoiceSession.objects.filter(
        engine_provider="livekit",
        room_name=room_name,
    ).first()
    if existing is not None:
        return existing
    return VoiceSession.objects.create(
        organisation=interaction.organisation,
        interaction=interaction,
        engine_provider="livekit",
        room_name=room_name,
        media_plane=VoiceSession.MediaPlane.CLOUD,
        status=VoiceSession.Status.ACTIVE,
        started_at=timezone.now(),
    )


async def access_token(row: WhatsAppVoiceConnection) -> str:
    if not row.access_token_vault_ref:
        raise ValidationError("WhatsApp access token is missing.")
    secret = await aload_secret(
        organisation_id=row.organisation_id,
        ref=row.access_token_vault_ref,
    )
    token = str(secret.get("access_token") or "")
    if not token:
        raise ValidationError("WhatsApp access token is missing.")
    return token


def _iter_calls(payload: dict) -> list[dict]:
    calls: list[dict] = []
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            for call in value.get("calls") or []:
                if isinstance(call, dict):
                    calls.append(call)
    return calls


def _verify_signature(*, headers: dict, body: bytes) -> None:
    app_secret = (getattr(settings, "META_APP_SECRET", "") or "").strip()
    if not app_secret:
        # Without the secret nothing proves Meta sent this, and a forged call
        # would hold the tenant's credits.
        raise PermissionDeniedError(
            "WhatsApp webhooks need META_APP_SECRET to be verified."
        )
    header_map = {str(k).lower(): v for k, v in headers.items()}
    signature = str(header_map.get("x-hub-signature-256") or "")
    if not signature.startswith("sha256="):
        raise PermissionDeniedError("Missing Meta signature.")
    expected = hmac.new(
        app_secret.encode("utf-8"),
        body,
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(signature.removeprefix("sha256="), expected):
        raise PermissionDeniedError("Invalid Meta signature.")


def _payload(row: WhatsAppVoiceConnection) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "status": row.status,
        "whatsapp_phone_number_id": row.whatsapp_phone_number_id,
        "display_e164": row.display_e164,
        "cloud_api_version": row.cloud_api_version,
        "voice_agent_name": row.voice_agent_name,
        "webhook_url": _webhook_url(row.id),
        "connector_available": whatsapp_voice_settings_for(row.organisation)["enabled"],
        "last_error": row.last_error,
    }


def _webhook_url(connection_id: UUID) -> str:
    base = (
        getattr(settings, "PUBLIC_WEBHOOK_BASE_URL", "")
        or getattr(settings, "PUBLIC_API_BASE_URL", "")
        or "http://localhost:8000"
    ).rstrip("/")
    return f"{base}/api/v1/webhooks/whatsapp/{connection_id}"


async def _organisation(organisation_id: UUID) -> Organisation:
    try:
        return await Organisation.objects.aget(pk=organisation_id)
    except ObjectDoesNotExist as exc:
        raise NotFoundError("Organisation not found.") from exc


async def _centre(organisation: Organisation, centre_id: UUID) -> ContactCentre:
    centre = await ContactCentre.objects.filter(
        pk=centre_id, organisation=organisation
    ).afirst()
    if centre is None:
        raise NotFoundError("Contact centre not found.")
    assert_same_organisation(
        organisation=organisation,
        objects=[("contact_centre", centre)],
    )
    return centre
