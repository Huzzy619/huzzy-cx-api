"""Org-scoped SIP trunk and DID provisioning.

LiveKit and Twilio calls run outside database transactions; the rows they
depend on are written by short ``@atomic_core`` units before and after.
"""

import ipaddress
import logging
import secrets
import uuid
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import IntegrityError, transaction

from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, TenantIsolationError, ValidationError
from apps.common.tenancy import assert_same_organisation
from apps.contact_centres.cache import routing_changed
from apps.contact_centres.models import ChannelConnection, ContactCentre
from apps.integrations.services.security.vault import store_secret
from apps.organisations.models import Organisation
from apps.telephony.models import InboundDid, SipTrunk
from apps.telephony.providers.twilio_trunking import TwilioTrunkingClient
from apps.telephony.services.livekit.control import get_livekit_control, livekit_sip_uri
from apps.voice_agents.models import VoiceAgentVersion

logger = logging.getLogger(__name__)

TWILIO_CONNECT_FAILED = (
    "Twilio could not be connected. Check the account details, then try again."
)


async def list_trunks(*, organisation_id: UUID) -> list[dict]:
    trunks = (
        SipTrunk.objects.filter(organisation_id=organisation_id)
        .prefetch_related("dids")
        .order_by("name")
    )
    return [_trunk_payload(trunk, list(trunk.dids.all())) async for trunk in trunks]


async def create_trunk(
    *,
    organisation_id: UUID,
    contact_centre_id: UUID,
    name: str,
    numbers: list[str],
    allowed_addresses: list[str],
    auth_username: str = "",
    auth_password: str = "",
    outbound_address: str = "",
    outbound_transport: str = "tcp",
    outbound_auth_username: str = "",
    outbound_auth_password: str = "",
) -> dict:
    """Save a SIP trunk and set it up in LiveKit.

    It must be protected by allowed addresses or a password, or anyone could call
    through it. The rows are saved first. If LiveKit refuses, the trunk is
    disabled, so there is never an active one that does not work.
    """

    organisation = await _organisation(organisation_id)
    centre = await _centre(organisation, contact_centre_id)
    cleaned = [_e164(number) for number in numbers]
    _require_trunk_protection(allowed_addresses, auth_username, auth_password)
    await _reject_foreign_numbers(organisation, cleaned)
    outbound_address = _sip_host(outbound_address)

    trunk = await _create_livekit_trunk_rows(
        organisation=organisation,
        centre=centre,
        name=name.strip(),
        numbers=cleaned,
        allowed_addresses=list(allowed_addresses),
        auth_username=auth_username,
    )

    control = get_livekit_control()
    if control is None:
        await _disable(trunk)
        raise ValidationError("Calling is not set up for this workspace yet.")

    outbound_id = ""

    if outbound_address:
        # Without this leg the trunk cannot dial: campaigns and test calls
        # fail with missing_sip_trunk. The caller ID is one of its numbers.
        try:
            outbound_id = await control.create_outbound_trunk(
                name=f"{trunk.name} outbound",
                address=outbound_address,
                numbers=cleaned,
                auth_username=outbound_auth_username,
                auth_password=outbound_auth_password,
                transport=outbound_transport,
            )
        except Exception as exc:  # noqa: BLE001
            await _disable(trunk)
            logger.warning("Outbound trunk rejected for %s: %s", trunk.id, exc)
            raise ValidationError(
                "The outbound address was not accepted. Check the address and "
                "credentials, then try again."
            ) from exc

    try:
        trunk_id, rule_id = await control.provision_inbound(
            name=trunk.name,
            numbers=cleaned,
            allowed_addresses=list(allowed_addresses),
            auth_username=auth_username,
            auth_password=auth_password,
        )
    except Exception as exc:  # noqa: BLE001
        await _disable(trunk)
        logger.warning("Inbound trunk rejected for %s: %s", trunk.id, exc)
        raise ValidationError(
            "The trunk could not be set up. Check its numbers and protection, "
            "then try again."
        ) from exc

    await _activate_livekit_trunk(
        trunk=trunk, trunk_id=trunk_id, rule_id=rule_id, outbound_id=outbound_id
    )
    return await _trunk_read(trunk)


def _sip_host(value: str) -> str:
    """``host`` or ``host:port`` from what a user may paste (sip:host;...)."""

    host = (value or "").strip()
    if host.lower().startswith("sip:"):
        host = host[4:]

    host = host.split(";", 1)[0].split("@")[-1].strip().rstrip("/")
    if host and not all(part for part in host.split(":", 1)):
        raise ValidationError("outbound_address must be a host or host:port.")

    return host


@atomic_core
def _create_livekit_trunk_rows(
    *,
    organisation: Organisation,
    centre: ContactCentre,
    name: str,
    numbers: list[str],
    allowed_addresses: list[str],
    auth_username: str,
) -> SipTrunk:
    trunk = SipTrunk.objects.create(
        organisation=organisation,
        contact_centre=centre,
        name=name,
        allowed_addresses=allowed_addresses,
        auth_username=auth_username,
        provider="livekit",
    )

    for number in numbers:
        _bind_did.sync(trunk=trunk, e164=number, voice_agent_version=None)

    return trunk


@atomic_core
def _activate_livekit_trunk(
    *, trunk: SipTrunk, trunk_id: str, rule_id: str, outbound_id: str = ""
) -> None:
    trunk.livekit_trunk_id = trunk_id
    trunk.livekit_dispatch_rule_id = rule_id
    trunk.livekit_outbound_trunk_id = outbound_id
    trunk.save(
        update_fields=[
            "livekit_trunk_id",
            "livekit_dispatch_rule_id",
            "livekit_outbound_trunk_id",
            "updated_at",
        ]
    )

    ChannelConnection.objects.filter(inbound_dids__trunk=trunk).update(
        provider_account_id=trunk_id
    )
    # ``update`` sends no signal; the cached connection lists must still refresh.
    routing_changed(trunk.organisation_id)


async def _disable(trunk: SipTrunk) -> None:
    trunk.status = SipTrunk.Status.DISABLED
    await trunk.asave(update_fields=["status", "updated_at"])


async def connect_twilio(
    *,
    organisation_id: UUID,
    contact_centre_id: UUID,
    account_sid: str,
    auth_token: str,
    name: str = "",
    phone_number_sids: list[str] | None = None,
    e164_numbers: list[str] | None = None,
) -> dict:
    """Auto-wire Twilio Elastic SIP Trunking to LiveKit SIP."""

    sip_uri = livekit_sip_uri()
    if not sip_uri:
        raise ValidationError(
            "Connecting Twilio is not set up for this workspace yet: there is no "
            "public SIP address for Twilio to send calls to."
        )

    organisation = await _organisation(organisation_id)
    centre = await _centre(organisation, contact_centre_id)
    control = get_livekit_control()
    if control is None:
        raise ValidationError("Calling is not set up for this workspace yet.")

    client = TwilioTrunkingClient(account_sid=account_sid, auth_token=auth_token)
    available = await client.list_incoming_numbers()
    selected = _select_twilio_numbers(
        available,
        phone_number_sids=phone_number_sids or [],
        e164_numbers=e164_numbers or [],
    )
    if not selected:
        raise ValidationError("Select at least one Twilio phone number to connect.")

    cleaned = [_e164(row["e164"]) for row in selected]
    await _reject_foreign_numbers(organisation, cleaned)

    trunk_name = (name or f"Twilio {cleaned[0]}").strip()[:120]
    auth_username = f"kora_{secrets.token_hex(6)}"
    auth_password = secrets.token_urlsafe(24)
    domain_name = f"kora{uuid.uuid4().hex[:12]}.pstn.twilio.com"

    trunk = await _create_pending_twilio_trunk(
        organisation=organisation,
        centre=centre,
        name=trunk_name,
        account_sid=account_sid,
        auth_token=auth_token,
        auth_username=auth_username,
        allowed_addresses=list(settings.TWILIO_SIP_SIGNALLING_CIDRS),
    )

    # What exists so far, so a failure can remove it.
    twilio_trunk_sid = credential_list_sid = ""
    inbound_id = rule_id = outbound_id = ""

    async def abandon(error: Exception) -> None:
        await _abandon_twilio_connect(
            trunk,
            error,
            client=client,
            control=control,
            twilio_trunk_sid=twilio_trunk_sid,
            credential_list_sid=credential_list_sid,
            rule_id=rule_id,
            livekit_trunk_ids=[i for i in (inbound_id, outbound_id) if i],
        )

    try:
        twilio_trunk = await client.create_trunk(
            friendly_name=f"Kora {trunk_name}"[:64],
            domain_name=domain_name,
        )
        twilio_trunk_sid = str(twilio_trunk.get("sid") or "")
        termination_uri = str(twilio_trunk.get("domain_name") or domain_name).strip()

        if not twilio_trunk_sid:
            raise ValidationError("Twilio did not return a trunk SID.")

        await client.create_origination_url(trunk_sid=twilio_trunk_sid, sip_url=sip_uri)

        credential_list = await client.create_credential_list(
            friendly_name=f"Kora {trunk_name}"[:64]
        )
        credential_list_sid = str(credential_list.get("sid") or "")
        if not credential_list_sid:
            raise ValidationError("Twilio did not return a credential list SID.")

        await client.create_credential(
            credential_list_sid=credential_list_sid,
            username=auth_username,
            password=auth_password,
        )

        await client.associate_credential_list(
            trunk_sid=twilio_trunk_sid,
            credential_list_sid=credential_list_sid,
        )

        for row in selected:
            await client.associate_phone_number(
                trunk_sid=twilio_trunk_sid,
                phone_number_sid=row["sid"],
            )

        inbound_id, rule_id = await control.provision_inbound(
            name=f"{trunk_name}-in",
            numbers=cleaned,
            # Twilio sends no digest credentials inbound; its addresses gate it.
            allowed_addresses=list(trunk.allowed_addresses),
            auth_username="",
            auth_password="",
        )

        outbound_id = await control.create_outbound_trunk(
            name=f"{trunk_name}-out",
            address=termination_uri,
            numbers=cleaned,
            auth_username=auth_username,
            auth_password=auth_password,
            transport="tcp",
        )
    except Exception as exc:  # noqa: BLE001
        await abandon(exc)

        if isinstance(exc, ValidationError):
            raise

        # The raw text can name our media server, so it only goes to the log.
        logger.warning("Twilio connect failed for trunk %s: %s", trunk.id, exc)
        raise ValidationError(TWILIO_CONNECT_FAILED) from exc

    try:
        await _activate_twilio_trunk(
            trunk=trunk,
            numbers=cleaned,
            twilio_trunk_sid=twilio_trunk_sid,
            termination_uri=termination_uri,
            inbound_id=inbound_id,
            outbound_id=outbound_id,
            rule_id=rule_id,
        )
    except Exception as exc:
        await abandon(exc)
        raise

    return await _trunk_read(trunk)


async def _abandon_twilio_connect(
    trunk: SipTrunk,
    error: Exception,
    *,
    client: TwilioTrunkingClient,
    control,
    twilio_trunk_sid: str,
    credential_list_sid: str,
    rule_id: str,
    livekit_trunk_ids: list[str],
) -> None:
    """Remove what a failed connect created, then record why it failed.

    Removal is best effort: whatever survives is named on the trunk so it can be
    deleted by hand, and the original error is the one reported.
    """

    left: list[str] = []

    async def remove(label: str, deletion) -> None:
        try:
            await deletion
        except Exception:  # noqa: BLE001
            logger.exception("trunk connect cleanup failed: %s", label)
            left.append(label)

    if rule_id or livekit_trunk_ids:
        await remove(
            f"call routing {rule_id} {' '.join(livekit_trunk_ids)}",
            control.remove_sip(rule_id=rule_id, trunk_ids=livekit_trunk_ids),
        )

    if twilio_trunk_sid:
        await remove(
            f"Twilio trunk {twilio_trunk_sid}",
            client.delete_trunk(trunk_sid=twilio_trunk_sid),
        )

    if credential_list_sid:
        await remove(
            f"Twilio credential list {credential_list_sid}",
            client.delete_credential_list(credential_list_sid=credential_list_sid),
        )

    note = f" Not removed: {', '.join(left)}." if left else ""
    trunk.status = SipTrunk.Status.ERROR
    trunk.connection_status = "error"
    reason = str(error) if isinstance(error, ValidationError) else TWILIO_CONNECT_FAILED
    trunk.last_error = f"{reason[: 2000 - len(note)]}{note}"
    await trunk.asave(
        update_fields=["status", "connection_status", "last_error", "updated_at"]
    )


@atomic_core
def _create_pending_twilio_trunk(
    *,
    organisation: Organisation,
    centre: ContactCentre,
    name: str,
    account_sid: str,
    auth_token: str,
    auth_username: str,
    allowed_addresses: list[str],
) -> SipTrunk:
    vault_ref = store_secret(
        organisation=organisation,
        payload={"auth_token": auth_token, "account_sid": account_sid},
    )
    return SipTrunk.objects.create(
        organisation=organisation,
        contact_centre=centre,
        name=name,
        provider="twilio",
        auth_username=auth_username,
        allowed_addresses=allowed_addresses,
        twilio_account_sid=account_sid.strip(),
        auth_token_vault_ref=vault_ref,
        status=SipTrunk.Status.PENDING,
        connection_status="pending",
    )


@atomic_core
def _activate_twilio_trunk(
    *,
    trunk: SipTrunk,
    numbers: list[str],
    twilio_trunk_sid: str,
    termination_uri: str,
    inbound_id: str,
    outbound_id: str,
    rule_id: str,
) -> None:
    trunk.twilio_trunk_sid = twilio_trunk_sid
    trunk.twilio_termination_uri = termination_uri
    trunk.livekit_trunk_id = inbound_id
    trunk.livekit_outbound_trunk_id = outbound_id
    trunk.livekit_dispatch_rule_id = rule_id
    trunk.status = SipTrunk.Status.ACTIVE
    trunk.connection_status = "active"
    trunk.last_error = ""
    trunk.save(
        update_fields=[
            "twilio_trunk_sid",
            "twilio_termination_uri",
            "livekit_trunk_id",
            "livekit_outbound_trunk_id",
            "livekit_dispatch_rule_id",
            "status",
            "connection_status",
            "last_error",
            "updated_at",
        ]
    )

    for number in numbers:
        _bind_did.sync(
            trunk=trunk,
            e164=number,
            voice_agent_version=None,
            provider_account_id=outbound_id,
            provider="twilio",
        )


async def list_twilio_numbers(
    *,
    organisation_id: UUID,
    account_sid: str,
    auth_token: str,
) -> list[dict[str, str]]:
    await _organisation(organisation_id)
    client = TwilioTrunkingClient(account_sid=account_sid, auth_token=auth_token)
    return await client.list_incoming_numbers()


async def bind_did(
    *,
    organisation_id: UUID,
    trunk_id: UUID,
    e164: str,
    voice_agent_version_id: UUID | None = None,
    auth_password: str = "",
) -> InboundDid:
    """Add a phone number to a trunk.

    Asking again for the same trunk returns the existing number. LiveKit replaces a
    trunk's settings as a whole and we do not store the SIP password, so it must be
    entered again. The number is removed if LiveKit refuses it.
    """

    organisation = await _organisation(organisation_id)
    trunk = await _trunk(organisation, trunk_id)
    if trunk.status != SipTrunk.Status.ACTIVE:
        raise ValidationError("Trunk is disabled.")

    number = _e164(e164)
    version = await _version(organisation, voice_agent_version_id)

    existing = await InboundDid.objects.filter(e164=number).afirst()
    if existing is not None:
        if existing.organisation_id != organisation.id:
            raise TenantIsolationError(
                "DID belongs to another organisation.",
                e164=number,
            )

        if existing.trunk_id != trunk.id:
            raise ValidationError("DID is already bound to another trunk.")

        return existing

    if trunk.livekit_trunk_id and trunk.auth_username and not auth_password:
        raise ValidationError("Enter the trunk's SIP password to add a number to it.")

    provider_account_id = (
        trunk.livekit_outbound_trunk_id or trunk.livekit_trunk_id or str(trunk.id)
    )
    provider = trunk.provider if trunk.provider else "livekit"
    did = await _bind_did(
        trunk=trunk,
        e164=number,
        voice_agent_version=version,
        provider_account_id=provider_account_id,
        provider=provider,
    )

    if trunk.livekit_trunk_id:
        numbers = [e164 async for e164 in trunk.dids.values_list("e164", flat=True)]
        control = get_livekit_control()

        try:
            if control is None:
                raise ValidationError("Calling is not set up for this workspace yet.")
            await control.add_inbound_number(
                trunk_id=trunk.livekit_trunk_id,
                name=trunk.name,
                numbers=numbers,
                allowed_addresses=list(trunk.allowed_addresses or []),
                auth_username=trunk.auth_username,
                auth_password=auth_password,
            )
        except Exception as exc:  # noqa: BLE001
            await _unbind_did(did)

            if isinstance(exc, ValidationError):
                raise

            logger.warning("Number %s rejected on trunk %s: %s", number, trunk.id, exc)
            raise ValidationError(
                "The number could not be added to this trunk."
            ) from exc

    return did


@atomic_core
def _unbind_did(did: InboundDid) -> None:
    connection = did.channel_connection
    did.delete()
    connection.delete()


async def disable_trunk(*, organisation_id: UUID, trunk_id: UUID) -> dict:
    """Stop a trunk taking calls: remove it from LiveKit, then mark it disabled.

    LiveKit answers any call that matches a trunk it holds, whatever our status
    says, so the rows only change once LiveKit has let go of the trunk.
    """

    organisation = await _organisation(organisation_id)
    trunk = await _trunk(organisation, trunk_id)
    await _remove_from_livekit(trunk)
    await _mark_disabled(trunk)

    return await _trunk_read(trunk)


async def _remove_from_livekit(trunk: SipTrunk) -> None:
    trunk_ids = [trunk.livekit_trunk_id, trunk.livekit_outbound_trunk_id]
    if not trunk.livekit_dispatch_rule_id and not any(trunk_ids):
        return

    control = get_livekit_control()
    if control is None:
        raise ValidationError("Calling is not set up for this workspace yet.")

    try:
        await control.remove_sip(
            rule_id=trunk.livekit_dispatch_rule_id, trunk_ids=trunk_ids
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Trunk %s was not removed from the media server: %s", trunk.id, exc
        )
        raise ValidationError(
            "The trunk could not be disabled, so it is still taking calls. "
            "Try again in a moment."
        ) from exc


@atomic_core
def _mark_disabled(trunk: SipTrunk) -> None:
    trunk.status = SipTrunk.Status.DISABLED
    trunk.connection_status = "disabled"
    trunk.livekit_trunk_id = ""
    trunk.livekit_outbound_trunk_id = ""
    trunk.livekit_dispatch_rule_id = ""
    trunk.save(
        update_fields=[
            "status",
            "connection_status",
            "livekit_trunk_id",
            "livekit_outbound_trunk_id",
            "livekit_dispatch_rule_id",
            "updated_at",
        ]
    )

    trunk.dids.update(status=InboundDid.Status.DISABLED)
    ChannelConnection.objects.filter(inbound_dids__trunk=trunk).update(
        status=ChannelConnection.Status.DISABLED
    )
    # ``update`` sends no signal; the cached connection lists must still refresh.
    routing_changed(trunk.organisation_id)


@atomic_core
def _bind_did(
    *,
    trunk: SipTrunk,
    e164: str,
    voice_agent_version: VoiceAgentVersion | None,
    provider_account_id: str | None = None,
    provider: str = "livekit",
) -> InboundDid:
    account_id = provider_account_id or (
        trunk.livekit_outbound_trunk_id or trunk.livekit_trunk_id or str(trunk.id)
    )
    try:
        with transaction.atomic():
            connection = ChannelConnection.objects.create(
                organisation=trunk.organisation,
                contact_centre=trunk.contact_centre,
                channel=ChannelConnection.Channel.VOICE,
                provider=provider,
                provider_account_id=account_id,
                inbound_number=e164,
                credential_reference="",
                status=ChannelConnection.Status.ACTIVE,
            )
            return InboundDid.objects.create(
                organisation=trunk.organisation,
                trunk=trunk,
                e164=e164,
                voice_agent_version=voice_agent_version,
                channel_connection=connection,
            )
    except IntegrityError as exc:
        existing = InboundDid.objects.filter(e164=e164).first()
        if existing is not None and existing.organisation_id != trunk.organisation_id:
            raise TenantIsolationError(
                "DID belongs to another organisation.",
                e164=e164,
            ) from exc

        raise ValidationError("DID is already in use.") from exc


def _select_twilio_numbers(
    available: list[dict[str, str]],
    *,
    phone_number_sids: list[str],
    e164_numbers: list[str],
) -> list[dict[str, str]]:
    """The Twilio numbers that were chosen, by id or by number, without repeats.

    With nothing chosen, an account with a single number uses it. With several, the
    empty result makes the caller ask.
    """

    by_sid = {row["sid"]: row for row in available if row.get("sid")}
    by_e164 = {row["e164"]: row for row in available if row.get("e164")}
    selected: list[dict[str, str]] = []
    seen: set[str] = set()
    for sid in phone_number_sids:
        row = by_sid.get(sid)
        if row is None:
            raise ValidationError(f"Unknown Twilio phone number SID: {sid}")

        if row["sid"] not in seen:
            selected.append(row)
            seen.add(row["sid"])

    for number in e164_numbers:
        cleaned = _e164(number)
        row = by_e164.get(cleaned)
        if row is None:
            raise ValidationError(f"Unknown Twilio number: {cleaned}")

        if row["sid"] not in seen:
            selected.append(row)
            seen.add(row["sid"])

    if not phone_number_sids and not e164_numbers and len(available) == 1:
        return available

    return selected


async def _reject_foreign_numbers(
    organisation: Organisation, numbers: list[str]
) -> None:
    foreign = await (
        InboundDid.objects.filter(e164__in=numbers)
        .exclude(organisation=organisation)
        .values_list("e164", flat=True)
        .afirst()
    )
    if foreign is not None:
        raise TenantIsolationError(
            "DID belongs to another organisation.",
            e164=foreign,
        )


async def _trunk_read(trunk: SipTrunk) -> dict:
    dids = [did async for did in trunk.dids.all()]
    return _trunk_payload(trunk, dids)


def _did_summary(did: InboundDid) -> dict:
    return {
        "id": did.id,
        "e164": did.e164,
        "status": did.status,
        "voice_agent_version_id": did.voice_agent_version_id,
        "workflow_definition_id": did.workflow_definition_id,
    }


def _trunk_payload(trunk: SipTrunk, dids) -> dict:
    """A trunk with its numbers, as the telephony page shows it."""

    records = [_did_summary(did) if not isinstance(did, str) else None for did in dids]
    e164s = [did if isinstance(did, str) else did.e164 for did in dids]
    return {
        "id": trunk.id,
        "name": trunk.name,
        "status": trunk.status,
        # The media server's ids and name stay internal.
        "provider": "twilio" if trunk.provider == "twilio" else "sip",
        "twilio_trunk_sid": trunk.twilio_trunk_sid,
        "twilio_termination_uri": trunk.twilio_termination_uri,
        "connection_status": trunk.connection_status or trunk.status,
        "last_error": trunk.last_error,
        "sip_uri": livekit_sip_uri(),
        "dids": e164s,
        "did_records": [row for row in records if row is not None],
    }


def _require_trunk_protection(
    allowed_addresses: list[str], auth_username: str, auth_password: str
) -> None:
    """An open inbound trunk lets anyone who finds it run the tenant's agent."""

    for address in allowed_addresses:
        try:
            network = ipaddress.ip_network(address, strict=False)
        except ValueError:
            raise ValidationError(
                f"Allowed address {address!r} is not an IP address or CIDR block."
            ) from None

        if network.prefixlen == 0:
            raise ValidationError(f"Allowed address {address!r} allows everyone.")

    if not allowed_addresses and not (auth_username and auth_password):
        raise ValidationError(
            "Protect the trunk: list your carrier's IP addresses, or set both a "
            "SIP username and password."
        )


def _e164(number: str) -> str:
    cleaned = "".join(number.split())
    if not cleaned.startswith("+") or not cleaned[1:].isdigit():
        raise ValidationError("DID must be E.164.", number=number)

    return cleaned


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


async def _trunk(organisation: Organisation, trunk_id: UUID) -> SipTrunk:
    trunk = await SipTrunk.objects.filter(
        pk=trunk_id, organisation=organisation
    ).afirst()
    if trunk is None:
        raise NotFoundError("SIP trunk not found.")

    return trunk


async def _version(
    organisation: Organisation, version_id: UUID | None
) -> VoiceAgentVersion | None:
    if version_id is None:
        return None

    version = await (
        VoiceAgentVersion.objects.select_related("voice_agent")
        .filter(pk=version_id)
        .afirst()
    )
    if version is None:
        raise NotFoundError("Voice agent version not found.")

    if version.voice_agent.organisation_id != organisation.id:
        raise TenantIsolationError(
            "Voice agent version does not belong to this organisation."
        )

    return version
