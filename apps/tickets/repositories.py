"""Database access for tickets, ticket types and the help desk connection."""

from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone

from apps.common.base_repository import BaseRepository
from apps.integrations.models import SupportCase
from apps.tickets.models import HelpDeskConnection, TicketType


class HelpDeskRepository(BaseRepository[HelpDeskConnection]):
    model = HelpDeskConnection

    async def for_organisation(self, organisation_id) -> HelpDeskConnection | None:
        return await self.afilter_first(
            organisation_id=organisation_id, related_objects=["tool__source"]
        )

    async def for_ticket(self, ticket: SupportCase) -> HelpDeskConnection | None:
        """The working connection to the account this ticket is in."""

        return await self.afilter_first(
            organisation_id=ticket.organisation_id,
            provider=ticket.provider,
            account=ticket.provider_account,
            status=HelpDeskConnection.Status.CONNECTED,
        )

    async def followed_ids(self, providers: list[str]) -> list:
        """Working connections with at least one ticket to follow."""

        sent = SupportCase.objects.filter(
            organisation_id=OuterRef("organisation_id"),
            provider=OuterRef("provider"),
            provider_account=OuterRef("account"),
            delivery_status=SupportCase.Delivery.SENT,
        ).exclude(external_reference="")

        rows = self.filter(
            provider__in=providers, status=HelpDeskConnection.Status.CONNECTED
        ).filter(Exists(sent))
        return [pk async for pk in rows.values_list("id", flat=True)]


class TicketTypeRepository(BaseRepository[TicketType]):
    model = TicketType

    async def for_organisation(self, organisation_id) -> list[TicketType]:
        rows = self.filter(organisation_id=organisation_id)
        return [row async for row in rows.order_by("position", "created_at")]


class TicketRepository(BaseRepository[SupportCase]):
    model = SupportCase
    _related = ["customer", "ticket_type", "raised_by"]

    async def in_organisation(self, *, organisation_id, ticket_id):
        return await self.afilter_first(
            organisation_id=organisation_id,
            id=ticket_id,
            related_objects=self._related,
        )

    def search(
        self,
        *,
        organisation_id,
        query: str = "",
        delivery: str = "",
        interaction_id=None,
        customer_id=None,
    ):
        rows = self.filter(
            organisation_id=organisation_id, related_objects=self._related
        )

        if delivery:
            rows = rows.filter(delivery_status=delivery)
        if interaction_id:
            rows = rows.filter(interaction_id=interaction_id)
        if customer_id:
            rows = rows.filter(customer_id=customer_id)

        if query.strip():
            text = query.strip()
            rows = rows.filter(
                Q(reference__icontains=text)
                | Q(external_reference__icontains=text)
                | Q(subject__icontains=text)
                | Q(customer__display_name__icontains=text)
            )

        return rows.order_by("-created_at", "-id")

    def _in_help_desk(self, connection: HelpDeskConnection):
        return self.filter(
            organisation_id=connection.organisation_id,
            provider=connection.provider,
            provider_account=connection.account,
            delivery_status=SupportCase.Delivery.SENT,
        ).exclude(external_reference="")

    async def sent_to(self, connection, numbers: list[str]) -> list[SupportCase]:
        rows = self._in_help_desk(connection).filter(external_reference__in=numbers)
        return [row async for row in rows]

    async def first_sent_at(self, connection):
        rows = self._in_help_desk(connection).order_by("created_at")
        return await rows.values_list("created_at", flat=True).afirst()

    async def unfinished(
        self, connection, *, checked_before, limit: int
    ) -> list[SupportCase]:
        """Tickets not closed yet and not looked at lately, longest ago first."""

        rows = (
            self._in_help_desk(connection)
            .exclude(status=SupportCase.Status.CLOSED)
            .filter(
                Q(status_checked_at__isnull=True)
                | Q(status_checked_at__lte=checked_before)
            )
            .order_by(F("status_checked_at").asc(nulls_first=True))
        )
        return [row async for row in rows[:limit]]

    async def due_ids(self, limit: int) -> list:
        """Tickets ready to send, for organisations whose help desk works."""

        now = timezone.now()
        rows = (
            self.filter(
                delivery_status=SupportCase.Delivery.SENDING,
                organisation__help_desk__status=HelpDeskConnection.Status.CONNECTED,
            )
            .filter(Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now))
            .filter(Q(claimed_until__isnull=True) | Q(claimed_until__lte=now))
            .order_by("created_at")
            .values_list("id", flat=True)[:limit]
        )
        return [pk async for pk in rows]


help_desk_repository = HelpDeskRepository()
ticket_type_repository = TicketTypeRepository()
ticket_repository = TicketRepository()
