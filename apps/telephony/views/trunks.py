"""Org-scoped SIP trunk routes."""

from uuid import UUID

from ninja import Router
from ninja.errors import HttpError
from ninja.pagination import paginate

from apps.common.exceptions import KoraError
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.interactions.models import Interaction
from apps.telephony.schemas import (
    DidBind,
    DidOrchestrationPatch,
    DidRead,
    SipTrunkCreate,
    SipTrunkRead,
    TransferRequest,
    TransferResult,
    TwilioConnectRequest,
    TwilioNumberRead,
    TwilioNumbersRequest,
    WhatsAppConnectionRead,
    WhatsAppConnectorStatus,
    WhatsAppConnectRequest,
)
from apps.telephony.services import provision, whatsapp

router = Router(tags=["telephony"], auth=UniversalAuthBearer())


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


@router.get("/trunks", response=list[SipTrunkRead])
@paginate(PageEnvelope)
@require_permission(Permission.ROUTING_READ)
async def list_trunks(request):
    return await provision.list_trunks(organisation_id=request.auth.organisation_id)


@router.post("/trunks", response={201: SipTrunkRead})
@require_permission(Permission.ROUTING_MANAGE)
async def post_trunk(request, payload: SipTrunkCreate):
    try:
        trunk = await provision.create_trunk(
            organisation_id=request.auth.organisation_id,
            contact_centre_id=payload.contact_centre_id,
            name=payload.name,
            numbers=payload.numbers,
            allowed_addresses=payload.allowed_addresses,
            auth_username=payload.auth_username,
            auth_password=payload.auth_password,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, trunk


@router.post("/twilio/connect", response={201: SipTrunkRead})
@require_permission(Permission.ROUTING_MANAGE)
async def connect_twilio(request, payload: TwilioConnectRequest):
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
        raise _http(exc) from exc
    return 201, trunk


@router.post("/twilio/numbers", response=list[TwilioNumberRead])
@require_permission(Permission.ROUTING_MANAGE)
async def list_twilio_numbers(request, payload: TwilioNumbersRequest):
    try:
        numbers = await provision.list_twilio_numbers(
            organisation_id=request.auth.organisation_id,
            account_sid=payload.account_sid,
            auth_token=payload.auth_token,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return numbers


@router.get("/config", response=dict)
@require_permission(Permission.ROUTING_READ)
async def telephony_config(request):
    from apps.organisations.models import Organisation
    from apps.telephony.services.capabilities import telephony_capabilities

    org = await Organisation.objects.filter(pk=request.auth.organisation_id).afirst()
    caps = telephony_capabilities(organisation=org)
    return {
        "sip_uri": caps["sip_uri"],
        "sip_pstn": caps["sip_pstn"],
        "whatsapp_voice": caps["whatsapp_voice"],
        "whatsapp_voice_platform": caps["whatsapp_voice_platform"],
        "whatsapp_connector_available": caps["whatsapp_voice"],
        "cloud_worker_required": caps["cloud_worker_required"],
        "cloud_simulations": caps["cloud_simulations"],
    }


@router.get("/whatsapp/status", response=WhatsAppConnectorStatus)
@require_permission(Permission.ROUTING_READ)
async def whatsapp_status(request):
    from apps.organisations.models import Organisation
    from apps.telephony.services.capabilities import whatsapp_voice_settings_for

    org = await Organisation.objects.filter(pk=request.auth.organisation_id).afirst()
    if org is None:
        return {"available": False}
    return {"available": whatsapp_voice_settings_for(org)["enabled"]}


@router.get("/whatsapp/connections", response=list[WhatsAppConnectionRead])
@paginate(PageEnvelope)
@require_permission(Permission.ROUTING_READ)
async def list_whatsapp_connections(request):
    return await whatsapp.list_connections(organisation_id=request.auth.organisation_id)


@router.post("/whatsapp/connect", response={201: WhatsAppConnectionRead})
@require_permission(Permission.ROUTING_MANAGE)
async def connect_whatsapp(request, payload: WhatsAppConnectRequest):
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
        raise _http(exc) from exc
    return 201, connection


@router.post("/trunks/{trunk_id}/disable", response=SipTrunkRead)
@require_permission(Permission.ROUTING_MANAGE)
async def disable_trunk(request, trunk_id: UUID):
    try:
        trunk = await provision.disable_trunk(
            organisation_id=request.auth.organisation_id,
            trunk_id=trunk_id,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return trunk


@router.post("/trunks/{trunk_id}/dids", response={201: DidRead})
@require_permission(Permission.ROUTING_MANAGE)
async def post_did(request, trunk_id: UUID, payload: DidBind):
    try:
        did = await provision.bind_did(
            organisation_id=request.auth.organisation_id,
            trunk_id=trunk_id,
            e164=payload.e164,
            voice_agent_version_id=payload.voice_agent_version_id,
            auth_password=payload.auth_password,
        )
        if payload.workflow_definition_id is not None:
            from apps.workflows.services.binds import patch_inbound_did

            did = await patch_inbound_did(
                organisation_id=request.auth.organisation_id,
                did_id=did.id,
                workflow_definition_id=payload.workflow_definition_id,
            )
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, did


@router.patch("/dids/{did_id}", response=DidRead)
@require_permission(Permission.ROUTING_MANAGE)
async def patch_did(request, did_id: UUID, payload: DidOrchestrationPatch):
    """
    Set Simple (agent) and/or Orchestrated (workflow) binds.
    Clearing workflow restores simple path.
    """
    from apps.workflows.services.binds import patch_inbound_did

    try:
        did = await patch_inbound_did(
            organisation_id=request.auth.organisation_id,
            did_id=did_id,
            voice_agent_version_id=payload.voice_agent_version_id,
            workflow_definition_id=payload.workflow_definition_id,
            clear_workflow=payload.clear_workflow,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return {
        "id": did.id,
        "e164": did.e164,
        "status": did.status,
        "trunk_id": did.trunk_id,
        "voice_agent_version_id": did.voice_agent_version_id,
        "workflow_definition_id": did.workflow_definition_id,
    }


@router.post(
    "/interactions/{interaction_id}/transfer",
    response={501: TransferResult},
)
@require_permission(Permission.INTERACTIONS_TRANSFER)
async def transfer_interaction(request, interaction_id: UUID, payload: TransferRequest):
    exists = await Interaction.objects.filter(
        pk=interaction_id,
        organisation_id=request.auth.organisation_id,
    ).aexists()
    if not exists:
        raise HttpError(404, "Interaction not found.")
    return 501, provision.warm_transfer(destination=payload.destination)
