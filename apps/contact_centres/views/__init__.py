"""Contact centre, escalation queue and voice channel connection routes."""

from __future__ import annotations

from uuid import UUID

from django.shortcuts import get_object_or_404
from ninja import Router
from ninja.errors import HttpError

from apps.common.exceptions import KoraError
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer
from apps.contact_centres.models import ChannelConnection, ContactCentre, Queue
from apps.contact_centres.schemas import (
    ChannelConnectionCreate,
    ChannelConnectionRead,
    ContactCentreCreate,
    ContactCentreRead,
    QueueCreate,
    QueueRead,
)
from apps.contact_centres.services import (
    create_channel_connection,
    create_contact_centre,
    create_queue,
)
from apps.organisations.models import Organisation

router = Router(tags=["contact-centres"], auth=UniversalAuthBearer())


def _organisation(request) -> Organisation:
    return get_object_or_404(Organisation, pk=request.auth.organisation_id)


def _centre(request, centre_id: UUID) -> ContactCentre:
    return get_object_or_404(
        ContactCentre.objects.filter(organisation_id=request.auth.organisation_id),
        id=centre_id,
    )


@router.get("", response=list[ContactCentreRead])
def list_contact_centres(request):
    request.auth.require(Permission.ROUTING_READ)
    return ContactCentre.objects.filter(
        organisation_id=request.auth.organisation_id
    ).order_by("name")


@router.post("", response={201: ContactCentreRead})
def post_contact_centre(request, payload: ContactCentreCreate):
    request.auth.require(Permission.ROUTING_MANAGE)
    try:
        centre = create_contact_centre(
            organisation=_organisation(request),
            name=payload.name,
            timezone=payload.timezone,
        )
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc
    return 201, centre


@router.get("/{centre_id}", response=ContactCentreRead)
def get_contact_centre(request, centre_id: UUID):
    request.auth.require(Permission.ROUTING_READ)
    return _centre(request, centre_id)


@router.get("/{centre_id}/queues", response=list[QueueRead])
def list_queues(request, centre_id: UUID):
    request.auth.require(Permission.ROUTING_READ)
    centre = _centre(request, centre_id)
    return Queue.objects.filter(contact_centre=centre).order_by("name")


@router.post("/{centre_id}/queues", response={201: QueueRead})
def post_queue(request, centre_id: UUID, payload: QueueCreate):
    request.auth.require(Permission.ROUTING_MANAGE)
    centre = _centre(request, centre_id)
    try:
        queue = create_queue(
            organisation=centre.organisation,
            contact_centre=centre,
            name=payload.name,
            routing_strategy=payload.routing_strategy,
            max_wait_seconds=payload.max_wait_seconds,
        )
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc
    return 201, queue


@router.get("/{centre_id}/channels", response=list[ChannelConnectionRead])
def list_channels(request, centre_id: UUID):
    request.auth.require(Permission.ROUTING_READ)
    centre = _centre(request, centre_id)
    return ChannelConnection.objects.filter(contact_centre=centre).order_by(
        "inbound_number"
    )


@router.post("/{centre_id}/channels", response={201: ChannelConnectionRead})
def post_channel(request, centre_id: UUID, payload: ChannelConnectionCreate):
    request.auth.require(Permission.ROUTING_MANAGE)
    centre = _centre(request, centre_id)
    try:
        connection = create_channel_connection(
            organisation=centre.organisation,
            contact_centre=centre,
            channel=payload.channel,
            provider=payload.provider,
            provider_account_id=payload.provider_account_id,
            inbound_number=payload.inbound_number,
            credential_reference=payload.credential_reference,
        )
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc
    return 201, connection
