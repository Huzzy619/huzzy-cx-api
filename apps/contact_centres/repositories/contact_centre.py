from __future__ import annotations

from apps.common.base_repository import BaseRepository
from apps.contact_centres.models import ChannelConnection, ContactCentre, Queue


class ContactCentreRepository(BaseRepository[ContactCentre]):
    model = ContactCentre

    async def for_organisation(self, organisation_id) -> list[ContactCentre]:
        qs = self.filter(organisation_id=organisation_id).order_by("name")
        return [centre async for centre in qs]

    async def in_organisation(
        self, *, organisation_id, centre_id
    ) -> ContactCentre | None:
        return await self.afilter_first(
            related_objects=["organisation"],
            organisation_id=organisation_id,
            id=centre_id,
        )


class QueueRepository(BaseRepository[Queue]):
    model = Queue

    async def for_centre(self, centre: ContactCentre) -> list[Queue]:
        qs = self.filter(contact_centre=centre).order_by("name")
        return [queue async for queue in qs]


class ChannelConnectionRepository(BaseRepository[ChannelConnection]):
    model = ChannelConnection

    async def for_centre(self, centre: ContactCentre) -> list[ChannelConnection]:
        qs = self.filter(contact_centre=centre).order_by("inbound_number")
        return [connection async for connection in qs]


contact_centre_repository = ContactCentreRepository()
queue_repository = QueueRepository()
channel_connection_repository = ChannelConnectionRepository()
