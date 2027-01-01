"""Org-scoped SIP trunk routes."""

from uuid import UUID

from ninja import Router
from ninja.pagination import paginate

from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.telephony.cache import trunks_cache, whatsapp_connections_cache
from apps.telephony.schemas import (
    DidBind,
    DidOrchestrationPatch,
    DidRead,
    SipTrunkCreate,
    SipTrunkRead,
    TwilioConnectRequest,
    TwilioNumberRead,
    TwilioNumbersRequest,
    WhatsAppConnectionRead,
    WhatsAppConnectorStatus,
    WhatsAppConnectRequest,
)
from apps.telephony.services import whatsapp
from apps.telephony.services.setup import provision
from apps.telephony.services.setup.config import (
    TelephonyConfigService,
    WhatsAppStatusService,
)

router = Router(tags=["telephony"], auth=UniversalAuthBearer())


@router.get("/trunks", response=list[SipTrunkRead])
@paginate(PageEnvelope)
@require_permission(Permission.ROUTING_READ)
async def list_trunks(request):
    """The organisation's phone connections and their numbers.

    Used by: web Settings > Telephony, Settings and Overview.
    """

    org_id = request.auth.organisation_id
    return await trunks_cache.aget_or_build(
        lambda: provision.list_trunks(organisation_id=org_id), scope_id=org_id
    )


@router.post("/trunks", response={201: SipTrunkRead})
@require_permission(Permission.ROUTING_MANAGE)
async def post_trunk(request, payload: SipTrunkCreate):
    """Connect phone numbers over SIP from the organisation's own provider.

    Used by: web Settings > Telephony > SIP trunk.
    """

    try:
        trunk = await provision.create_trunk(
            organisation_id=request.auth.organisation_id,
            contact_centre_id=payload.contact_centre_id,
            name=payload.name,
            numbers=payload.numbers,
            allowed_addresses=payload.allowed_addresses,
            auth_username=payload.auth_username,
            auth_password=payload.auth_password,
            outbound_address=payload.outbound_address,
            outbound_transport=payload.outbound_transport,
            outbound_auth_username=payload.outbound_auth_username,
            outbound_auth_password=payload.outbound_auth_password,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return 201, trunk


@router.post("/twilio/connect", response={201: SipTrunkRead})
@require_permission(Permission.ROUTING_MANAGE)
async def connect_twilio(request, payload: TwilioConnectRequest):
    """Connect numbers from a Twilio account.

    Used by: web Settings > Telephony > Twilio.
    """

    try:
        trunk = await provision.connect_twilio(
            organisation_id=request.auth.organisation_id,
            contact_centre_id=payload.contact_centre_id,
            account_sid=payload.account_sid,
            auth_token=payload.auth_token,
            name=payload.name,
            phone_number_sids=payload.phone_number_sids,
            e164_numbers=payload.e164_numbers,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return 201, trunk


@router.post("/twilio/numbers", response=list[TwilioNumberRead])
@require_permission(Permission.ROUTING_MANAGE)
async def list_twilio_numbers(request, payload: TwilioNumbersRequest):
    """The numbers in a Twilio account, to choose from.

    A POST because it carries the account's token.

    Used by: web Settings > Telephony > Twilio.
    """

    try:
        numbers = await provision.list_twilio_numbers(
            organisation_id=request.auth.organisation_id,
            account_sid=payload.account_sid,
            auth_token=payload.auth_token,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return numbers


@router.get("/config", response=dict)
@require_permission(Permission.ROUTING_READ)
async def telephony_config(request):
    """Which kinds of calling this organisation can use, and the SIP address to give a
    provider.

    Used by: web Settings > Telephony.
    """

    return await TelephonyConfigService(
        organisation_id=request.auth.organisation_id
    ).process()


@router.get("/whatsapp/status", response=WhatsAppConnectorStatus)
@require_permission(Permission.ROUTING_READ)
async def whatsapp_status(request):
    """Whether WhatsApp calling is available on this deployment.

    Used by: no app calls it yet.
    """

    return await WhatsAppStatusService(
        organisation_id=request.auth.organisation_id
    ).process()


@router.get("/whatsapp/connections", response=list[WhatsAppConnectionRead])
@paginate(PageEnvelope)
@require_permission(Permission.ROUTING_READ)
async def list_whatsapp_connections(request):
    """The organisation's WhatsApp calling numbers.

    Used by: web Settings > Telephony > WhatsApp.
    """

    org_id = request.auth.organisation_id
    return await whatsapp_connections_cache.aget_or_build(
        lambda: whatsapp.list_connections(organisation_id=org_id), scope_id=org_id
    )


@router.post("/whatsapp/connect", response={201: WhatsAppConnectionRead})
@require_permission(Permission.ROUTING_MANAGE)
async def connect_whatsapp(request, payload: WhatsAppConnectRequest):
    """Connect a WhatsApp number for calls.

    Used by: web Settings > Telephony > WhatsApp.
    """

    try:
        connection = await whatsapp.connect_whatsapp(
            organisation_id=request.auth.organisation_id,
            contact_centre_id=payload.contact_centre_id,
            whatsapp_phone_number_id=payload.whatsapp_phone_number_id,
            access_token=payload.access_token,
            name=payload.name,
            display_e164=payload.display_e164,
            cloud_api_version=payload.cloud_api_version,
            voice_agent_name=payload.voice_agent_name,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return 201, connection


@router.post("/trunks/{trunk_id}/disable", response=SipTrunkRead)
@require_permission(Permission.ROUTING_MANAGE)
async def disable_trunk(request, trunk_id: UUID):
    """Turn off a phone connection, so its numbers stop answering.

    Used by: web Settings > Telephony.
    """

    try:
        trunk = await provision.disable_trunk(
            organisation_id=request.auth.organisation_id,
            trunk_id=trunk_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return trunk


@router.post("/trunks/{trunk_id}/dids", response={201: DidRead})
@require_permission(Permission.ROUTING_MANAGE)
async def post_did(request, trunk_id: UUID, payload: DidBind):
    """Add a number to a phone connection and choose what answers it.

    Used by: no app calls it yet; the console adds numbers with the connection.
    """

    try:
        did = await provision.bind_did(
            organisation_id=request.auth.organisation_id,
            trunk_id=trunk_id,
            e164=payload.e164,
            voice_agent_version_id=payload.voice_agent_version_id,
            auth_password=payload.auth_password,
        )
        if payload.workflow_definition_id is not None:
            from apps.workflows.services.binding.binds import patch_inbound_did

            did = await patch_inbound_did(
                organisation_id=request.auth.organisation_id,
                did_id=did.id,
                workflow_definition_id=payload.workflow_definition_id,
            )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return 201, did


@router.patch("/dids/{did_id}", response=DidRead)
@require_permission(Permission.ROUTING_MANAGE)
async def patch_did(request, did_id: UUID, payload: DidOrchestrationPatch):
    """Set Simple (agent) and/or Orchestrated (workflow) binds.
    Clearing workflow restores simple path.

    Used by: web Settings > Telephony > Numbers.
    """

    from apps.workflows.services.binding.binds import patch_inbound_did

    try:
        did = await patch_inbound_did(
            organisation_id=request.auth.organisation_id,
            did_id=did_id,
            voice_agent_version_id=payload.voice_agent_version_id,
            workflow_definition_id=payload.workflow_definition_id,
            clear_workflow=payload.clear_workflow,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return {
        "id": did.id,
        "e164": did.e164,
        "status": did.status,
        "trunk_id": did.trunk_id,
        "voice_agent_version_id": did.voice_agent_version_id,
        "workflow_definition_id": did.workflow_definition_id,
    }
