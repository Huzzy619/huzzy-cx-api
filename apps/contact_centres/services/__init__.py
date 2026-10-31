"""Contact-centre configuration services."""

from __future__ import annotations

from django.db import IntegrityError, transaction

from apps.common.exceptions import ValidationError
from apps.common.tenancy import assert_same_organisation
from apps.contact_centres.models import ChannelConnection, ContactCentre, Queue


@transaction.atomic
def create_contact_centre(*, organisation, name: str, timezone: str) -> ContactCentre:
    try:
        return ContactCentre.objects.create(
            organisation=organisation,
            name=name,
            timezone=timezone or "Africa/Lagos",
        )
    except IntegrityError as exc:
        raise ValidationError(
            "A contact centre with that name already exists."
        ) from exc


@transaction.atomic
def create_queue(
    *,
    organisation,
    contact_centre: ContactCentre,
    name: str,
    routing_strategy: str,
    max_wait_seconds: int,
) -> Queue:
    assert_same_organisation(
        organisation=organisation,
        objects=[("contact_centre", contact_centre)],
    )
    allowed = {choice for choice, _ in Queue.RoutingStrategy.choices}
    if routing_strategy not in allowed:
        raise ValidationError("Unknown routing strategy.")
    try:
        return Queue.objects.create(
            organisation=organisation,
            contact_centre=contact_centre,
            name=name,
            routing_strategy=routing_strategy,
            max_wait_seconds=max_wait_seconds,
        )
    except IntegrityError as exc:
        raise ValidationError("A queue with that name already exists.") from exc


@transaction.atomic
def create_channel_connection(
    *,
    organisation,
    contact_centre: ContactCentre,
    channel: str,
    provider: str,
    provider_account_id: str,
    inbound_number: str,
    credential_reference: str,
) -> ChannelConnection:
    assert_same_organisation(
        organisation=organisation,
        objects=[("contact_centre", contact_centre)],
    )
    if channel != ChannelConnection.Channel.VOICE:
        raise ValidationError("Only the voice channel is available in this release.")
    try:
        return ChannelConnection.objects.create(
            organisation=organisation,
            contact_centre=contact_centre,
            channel=channel,
            provider=provider,
            provider_account_id=provider_account_id,
            inbound_number=inbound_number,
            credential_reference=credential_reference,
        )
    except IntegrityError as exc:
        raise ValidationError(
            "That provider inbound number is already connected."
        ) from exc
