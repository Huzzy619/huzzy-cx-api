"""Clears cached routing data when a contact centre, queue or channel changes."""

from apps.common.cache_layer import invalidates_on
from apps.contact_centres.cache import routing_changed
from apps.contact_centres.models import ChannelConnection, ContactCentre, Queue


@invalidates_on(ContactCentre, Queue, ChannelConnection)
def routing_row_changed(row, *, deleted):
    routing_changed(row.organisation_id)
