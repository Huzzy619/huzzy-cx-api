from __future__ import annotations

from apps.common.base_repository import BaseRepository
from apps.contact_centres.models import ChannelConnection, ContactCentre, Queue


class ContactCentreRepository(BaseRepository[ContactCentre]):
    model = ContactCentre

    def for_organisation(self, organisation_id) -> list[ContactCentre]:
        return list(self.filter(organisation_id=organisation_id).order_by("name"))

    def in_organisation(self, *, organisation_id, centre_id) -> ContactCentre | None:
        return self.filter_first(organisation_id=organisation_id, id=centre_id)


class QueueRepository(BaseRepository[Queue]):
    model = Queue

    def for_centre(self, centre: ContactCentre) -> list[Queue]:
        return list(self.filter(contact_centre=centre).order_by("name"))


class ChannelConnectionRepository(BaseRepository[ChannelConnection]):
    model = ChannelConnection

    def for_centre(self, centre: ContactCentre) -> list[ChannelConnection]:
        return list(self.filter(contact_centre=centre).order_by("inbound_number"))


contact_centre_repository = ContactCentreRepository()
queue_repository = QueueRepository()
channel_connection_repository = ChannelConnectionRepository()
