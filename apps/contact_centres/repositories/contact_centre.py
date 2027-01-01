"""Database access for contact centres, queues and their channels."""

from apps.common.base_repository import BaseRepository
from apps.contact_centres.models import ChannelConnection, ContactCentre, Queue

# Stands in for a number on browser test calls; nobody can be called from it.
SIMULATION_NUMBER = "simulation"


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

    async def for_organisation(self, organisation_id) -> list[Queue]:
        qs = (
            self.filter(organisation_id=organisation_id)
            .select_related("contact_centre", "overflow_queue")
            .order_by("contact_centre__name", "name")
        )
        return [queue async for queue in qs]

    async def with_requirements(self, *, organisation_id, queue_id) -> Queue | None:
        return await self.afilter_first(
            related_objects=["contact_centre", "overflow_queue"],
            prefetch_related_objects=["requirements__skill"],
            organisation_id=organisation_id,
            id=queue_id,
        )


class ChannelConnectionRepository(BaseRepository[ChannelConnection]):
    model = ChannelConnection

    async def for_centre(self, centre: ContactCentre) -> list[ChannelConnection]:
        qs = self.filter(contact_centre=centre).order_by("inbound_number")
        return [connection async for connection in qs]

    async def voice_channels(self, organisation_id) -> list[ChannelConnection]:
        qs = (
            self.filter(
                organisation_id=organisation_id,
                channel=ChannelConnection.Channel.VOICE,
            )
            .exclude(inbound_number=SIMULATION_NUMBER)
            .order_by("inbound_number")
        )
        return [connection async for connection in qs]


contact_centre_repository = ContactCentreRepository()
queue_repository = QueueRepository()
channel_connection_repository = ChannelConnectionRepository()
