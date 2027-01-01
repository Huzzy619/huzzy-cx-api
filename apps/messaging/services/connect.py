"""Connect / list / disable messaging channels."""

import secrets
from uuid import UUID

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import IntegrityError, transaction

from apps.billing.services.plans.entitlements import require_plan_entitlement
from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.contact_centres.cache import routing_changed
from apps.contact_centres.models import ChannelConnection, ContactCentre
from apps.integrations.services.security.egress import assert_egress_allowed
from apps.integrations.services.security.vault import store_secret
from apps.messaging.models import MessageTemplate, MessagingChannel
from apps.messaging.registry import assert_connectable
from apps.messaging.services.text_agent.session import answering_agent
from apps.organisations.models import Organisation

CHANNEL_TYPE_FOR_PROVIDER = {
    "meta_cloud": MessagingChannel.ChannelType.WHATSAPP,
    "generic_webhook": MessagingChannel.ChannelType.WEBCHAT,
}


async def list_channels(*, organisation_id: UUID) -> list[dict]:
    rows = (
        MessagingChannel.objects.filter(organisation_id=organisation_id)
        .exclude(status=MessagingChannel.Status.DISABLED)
        .select_related("organisation", "contact_centre")
        .order_by("name")
    )
    return [await channel_payload(row) async for row in rows]


async def connect_channel(
    *,
    organisation_id: UUID,
    contact_centre_id: UUID,
    provider_type: str,
    name: str = "",
    phone_number_id: str = "",
    access_token: str = "",
    waba_id: str = "",
    display_address: str = "",
    outbound_url: str = "",
    signing_secret: str = "",
    verify_token: str = "",
    outbound_auth_header: str = "",
    inbound_path_map: dict | None = None,
) -> dict:
    """Connect a WhatsApp number or a customer's own messaging system.

    A webhook channel must have a signing secret, or anyone who found its address
    could write to it. The verify token is returned once here for the person to
    paste into the provider.
    """

    assert_connectable(provider_type)
    organisation = await _organisation(organisation_id)

    await require_plan_entitlement(
        organisation_id=organisation_id,
        entitlement=(
            "whatsapp_messaging" if provider_type == "meta_cloud" else "all_channels"
        ),
    )

    centre = await _centre(organisation, contact_centre_id)
    channel_type = CHANNEL_TYPE_FOR_PROVIDER[provider_type]
    label = (name or f"{channel_type} channel").strip()[:120]
    verify = (verify_token or secrets.token_urlsafe(24)).strip()

    vault_payload: dict = {}

    if access_token.strip():
        vault_payload["access_token"] = access_token.strip()
    if signing_secret.strip():
        vault_payload["signing_secret"] = signing_secret.strip()
    if outbound_auth_header.strip():
        vault_payload["outbound_auth_header"] = outbound_auth_header.strip()

    if provider_type == "meta_cloud":
        if not phone_number_id.strip() or not access_token.strip():
            raise ValidationError(
                "phone_number_id and access_token are required for Meta Cloud."
            )

        account_key = phone_number_id.strip()
        inbound = (display_address or f"wa:{account_key}")[:32]
        connection_channel = ChannelConnection.Channel.WHATSAPP
        provider_name = "meta_cloud"
    else:
        if not outbound_url.strip():
            raise ValidationError("outbound_url is required for generic webhook.")

        if not signing_secret.strip():
            raise ValidationError(
                "An inbound signing secret is required, so that only your server "
                "can send messages to this channel."
            )

        try:
            await assert_egress_allowed(outbound_url.strip())
        except ValidationError as exc:
            raise ValidationError(
                "The outbound URL must be a public https address."
            ) from exc

        account_key = secrets.token_hex(8)
        inbound = f"gw:{account_key}"[:32]
        connection_channel = ChannelConnection.Channel.WEBCHAT
        provider_name = "generic_webhook"

    row = await _create_channel(
        organisation=organisation,
        centre=centre,
        vault_payload=vault_payload,
        connection=dict(
            channel=connection_channel,
            provider=provider_name,
            provider_account_id=account_key[:200],
            inbound_number=inbound,
        ),
        channel=dict(
            name=label,
            channel_type=channel_type,
            provider_type=provider_type,
            phone_number_id=phone_number_id.strip()[:64],
            waba_id=waba_id.strip()[:64],
            display_address=(display_address or inbound)[:64],
            outbound_url=outbound_url.strip()[:512],
            inbound_path_map=inbound_path_map or {},
            webhook_verify_token=verify,
        ),
        has_signing_secret=bool(signing_secret),
    )

    payload = await channel_payload(row)
    payload["webhook_verify_token"] = verify

    return payload


@atomic_core
def _create_channel(
    *,
    organisation: Organisation,
    centre: ContactCentre,
    vault_payload: dict,
    connection: dict,
    channel: dict,
    has_signing_secret: bool,
) -> MessagingChannel:
    vault_ref = ""

    if vault_payload:
        vault_ref = store_secret(organisation=organisation, payload=vault_payload)

    channel_connection = ChannelConnection.objects.create(
        organisation=organisation,
        contact_centre=centre,
        credential_reference=(
            vault_ref or f"messaging://{connection['provider_account_id']}"
        ),
        status=ChannelConnection.Status.ACTIVE,
        **connection,
    )

    try:
        with transaction.atomic():
            return MessagingChannel.objects.create(
                organisation=organisation,
                contact_centre=centre,
                status=MessagingChannel.Status.ACTIVE,
                access_token_vault_ref=vault_ref,
                signing_secret_vault_ref=vault_ref if has_signing_secret else "",
                channel_connection=channel_connection,
                **channel,
            )
    except IntegrityError as exc:
        raise ValidationError("A channel with this name already exists.") from exc


@atomic_core
def disable_channel(*, organisation_id: UUID, channel_id: UUID) -> dict:
    row = (
        MessagingChannel.objects.select_for_update()
        .filter(organisation_id=organisation_id, pk=channel_id)
        .first()
    )
    if row is None:
        raise NotFoundError("Messaging channel not found.")

    row.status = MessagingChannel.Status.DISABLED
    row.save(update_fields=["status", "updated_at"])

    if row.channel_connection_id:
        ChannelConnection.objects.filter(pk=row.channel_connection_id).update(
            status=ChannelConnection.Status.DISABLED
        )
        # ``update`` sends no signal; the cached connection lists must still refresh.
        routing_changed(organisation_id)

    return _payload(row)


async def list_templates(*, organisation_id: UUID, channel_id: UUID) -> list[dict]:
    channel = await _channel(organisation_id, channel_id)
    rows = MessageTemplate.objects.filter(channel=channel).order_by("name")
    return [_template_payload(row) async for row in rows]


async def create_template(
    *,
    organisation_id: UUID,
    channel_id: UUID,
    name: str,
    locale: str = "en",
    components: list | None = None,
) -> dict:
    channel = await _channel(organisation_id, channel_id)
    if channel.provider_type != MessagingChannel.ProviderType.META_CLOUD:
        raise ValidationError("Templates are only supported for Meta Cloud channels.")

    try:
        row = await MessageTemplate.objects.acreate(
            organisation_id=organisation_id,
            channel=channel,
            name=name.strip()[:128],
            locale=(locale or "en")[:16],
            components=components or [],
        )
    except IntegrityError as exc:
        raise ValidationError("Template already exists for this locale.") from exc

    return _template_payload(row)


def _template_payload(row: MessageTemplate) -> dict:
    return {
        "id": str(row.id),
        "channel_id": str(row.channel_id),
        "name": row.name,
        "locale": row.locale,
        "components": row.components,
        "status": row.status,
    }


async def channel_payload(row: MessagingChannel) -> dict:
    return await sync_to_async(_payload)(row)


def _payload(row: MessagingChannel) -> dict:
    agent = answering_agent(row)
    return {
        "id": str(row.id),
        "name": row.name,
        "channel_type": row.channel_type,
        "provider_type": row.provider_type,
        "status": row.status,
        "contact_centre_id": str(row.contact_centre_id),
        "phone_number_id": row.phone_number_id,
        "waba_id": row.waba_id,
        "display_address": row.display_address,
        "outbound_url": row.outbound_url,
        "webhook_url": _webhook_url(row.id),
        "webhook_verify_token": None,  # only returned on connect
        "workflow_definition_id": (
            str(row.workflow_definition_id) if row.workflow_definition_id else None
        ),
        "voice_agent_id": str(row.voice_agent_id) if row.voice_agent_id else None,
        "answering_agent_id": str(agent.pk) if agent else None,
        "answering_agent_name": agent.name if agent else "",
        "last_error": row.last_error,
    }


def _webhook_url(channel_id) -> str:
    base = getattr(settings, "PUBLIC_API_BASE_URL", "") or ""
    base = base.rstrip("/")
    path = f"/api/v1/webhooks/messaging/{channel_id}"

    return f"{base}{path}" if base else path


async def _organisation(organisation_id: UUID) -> Organisation:
    org = await Organisation.objects.filter(pk=organisation_id).afirst()
    if org is None:
        raise NotFoundError("Organisation not found.")

    return org


async def _centre(organisation: Organisation, contact_centre_id: UUID) -> ContactCentre:
    centre = await ContactCentre.objects.filter(
        pk=contact_centre_id, organisation=organisation
    ).afirst()
    if centre is None:
        raise NotFoundError("Contact centre not found.")

    return centre


async def _channel(organisation_id: UUID, channel_id: UUID) -> MessagingChannel:
    row = await MessagingChannel.objects.filter(
        organisation_id=organisation_id, pk=channel_id
    ).afirst()
    if row is None:
        raise NotFoundError("Messaging channel not found.")

    return row
