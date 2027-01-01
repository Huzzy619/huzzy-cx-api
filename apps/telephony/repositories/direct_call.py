"""Database access for calls people place themselves, and the numbers they use."""

from apps.common.base_repository import BaseRepository
from apps.contact_centres.models import ChannelConnection
from apps.interactions.models import Interaction
from apps.interactions.origin import DIRECT_CALL
from apps.telephony.models import InboundDid, SipTrunk


class DirectCallRepository(BaseRepository[Interaction]):
    """Calls a person placed themselves: interactions with that origin."""

    model = Interaction

    def placed_by(self, *, organisation_id, user_id):
        return self.filter(
            organisation_id=organisation_id,
            assigned_user_id=user_id,
            metadata__origin=DIRECT_CALL,
            related_objects=["organisation", "customer"],
        ).order_by("-created_at")

    async def for_caller(
        self, *, organisation_id, user_id, interaction_id
    ) -> Interaction | None:
        return await (
            self.placed_by(organisation_id=organisation_id, user_id=user_id)
            .filter(pk=interaction_id)
            .afirst()
        )

    async def newest_with_status(
        self, *, organisation_id, user_id, statuses
    ) -> Interaction | None:
        return await (
            self.placed_by(organisation_id=organisation_id, user_id=user_id)
            .filter(status__in=statuses)
            .afirst()
        )

    async def ringing_since_before(self, moment, **owner) -> list[Interaction]:
        return [
            call
            async for call in self.filter(
                metadata__origin=DIRECT_CALL,
                status=Interaction.Status.RINGING,
                started_at__lt=moment,
                **owner,
            )
        ]

    async def unanswered_in_room(self, room_name: str) -> Interaction | None:
        return await self.filter(
            metadata__origin=DIRECT_CALL,
            status=Interaction.Status.RINGING,
            voice_sessions__room_name=room_name,
        ).afirst()


class OutboundNumberRepository(BaseRepository[InboundDid]):
    """The workspace's numbers that can place calls, not only receive them."""

    model = InboundDid

    def _callable(self, organisation_id):
        return (
            self.filter(
                organisation_id=organisation_id,
                status=InboundDid.Status.ACTIVE,
                trunk__status=SipTrunk.Status.ACTIVE,
                channel_connection__status=ChannelConnection.Status.ACTIVE,
                channel_connection__channel=ChannelConnection.Channel.VOICE,
                related_objects=[
                    "trunk",
                    "channel_connection__organisation",
                    "channel_connection__contact_centre",
                ],
            )
            .exclude(trunk__livekit_outbound_trunk_id="")
            .order_by("created_at")
        )

    async def for_organisation(self, organisation_id) -> list[InboundDid]:
        return [row async for row in self._callable(organisation_id)]

    async def in_organisation(self, *, organisation_id, number_id) -> InboundDid | None:
        return await self._callable(organisation_id).filter(pk=number_id).afirst()


direct_call_repository = DirectCallRepository()
outbound_number_repository = OutboundNumberRepository()
