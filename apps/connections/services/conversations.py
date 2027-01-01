"""Add each finished conversation to the customer's page in the CRM, once.

It is claimed before sending, so two workers can't both add it. When an answer
got lost the entry may already be there, so Kora looks before trying again.
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.common.outside import (
    RefusedError,
    SignInRefusedError,
    UnavailableError,
    UnclearError,
)
from apps.connections.models import CrmConnection, CrmPerson, CrmRecord
from apps.connections.providers import PROVIDERS
from apps.connections.providers.base import Conversation
from apps.connections.services.outage import mark_broken
from apps.connections.services.people import save_people
from apps.connections.services.recognition import customer_number, recognise_now
from apps.connections.services.sign_in import current_secret
from apps.interactions.models import Interaction, InteractionSummary
from apps.tickets.services.privacy import remove_secrets

logger = logging.getLogger(__name__)

Status = CrmRecord.Status

# The channels that come with a phone number.
_CHANNELS = [Interaction.Channel.VOICE, Interaction.Channel.WHATSAPP]
_OVER = [
    Interaction.Status.COMPLETED,
    Interaction.Status.FAILED,
    Interaction.Status.ABANDONED,
]
_SUMMARY_COMING = [
    Interaction.AIEnrichmentStatus.PENDING,
    Interaction.AIEnrichmentStatus.IN_PROGRESS,
]
# How long to wait for the summary, and how far back to look.
_SUMMARY_WAIT = timedelta(minutes=10)
_LOOK_BACK = timedelta(days=3)

_CLAIM = timedelta(minutes=5)
_WAITS = [60, 300, 900, 3600] + [3600 * 4] * 6
# Long enough for a person we just added to be read back.
_UNCLEAR_WAIT = 360


# --- Finding what to send ------------------------------------------------------


async def due_records(limit: int = 200) -> list[str]:
    """Queue newly finished conversations and return everything that is due."""

    connections = CrmConnection.objects.filter(
        status=CrmConnection.Status.CONNECTED,
        log_conversations=True,
        # Until everyone was read once, Kora can't tell who is missing.
        read_to__isnull=False,
    )
    async for connection in connections:
        await _queue_finished(connection, limit)

    now = timezone.now()
    due = (
        CrmRecord.objects.filter(
            status=Status.SENDING, connection__status=CrmConnection.Status.CONNECTED
        )
        .filter(Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now))
        .filter(Q(claimed_until__isnull=True) | Q(claimed_until__lte=now))
        .order_by("created_at")
        .values_list("id", flat=True)[:limit]
    )

    return [str(pk) async for pk in due]


async def _queue_finished(connection: CrmConnection, limit: int) -> None:
    now = timezone.now()
    finished = (
        Interaction.objects.filter(
            organisation_id=connection.organisation_id,
            is_simulation=False,
            channel__in=_CHANNELS,
            status__in=_OVER,
            ended_at__gte=max(connection.log_from, now - _LOOK_BACK),
        )
        .exclude(
            ai_enrichment_status__in=_SUMMARY_COMING,
            ended_at__gt=now - _SUMMARY_WAIT,
        )
        .exclude(crm_records__connection=connection)
        .order_by("ended_at")
        .values_list("id", flat=True)[:limit]
    )

    rows = [
        CrmRecord(
            organisation_id=connection.organisation_id,
            connection=connection,
            interaction_id=interaction_id,
        )
        async for interaction_id in finished
    ]

    await CrmRecord.objects.abulk_create(rows, ignore_conflicts=True)


# --- Sending -------------------------------------------------------------------


async def add_to_crm(record_id) -> str:
    """Add one conversation if it is due. Returns where it ended up."""

    record = await _claim(record_id=record_id)
    if record is None:
        return "not_due"

    connection = record.connection
    provider = PROVIDERS[connection.provider]
    maybe_sent = record.maybe_sent

    try:
        secret = await current_secret(connection.pk)
        person = record.person
        if person is None:
            person, several = await _whose(record=record)
            if several:
                return await _finish(record, Status.SEVERAL)
            if person is None and connection.add_new_people:
                person = await _add_person(provider, secret, record)
            if person is None:
                return await _finish(record, Status.NOBODY)

        entry = await conversation_of(record.interaction)

        if maybe_sent:
            found = await provider.find_conversation(
                secret, person_id=person.outside_id, conversation=entry
            )
            if found:
                return await _sent(record, person, found)

            maybe_sent = False

        # Only from here can this conversation be left half-saved.
        try:
            new_id = await provider.add_conversation(
                secret, person_id=person.outside_id, conversation=entry
            )
        except UnclearError:
            maybe_sent = True
            await CrmRecord.objects.filter(pk=record.pk).aupdate(person=person)
            raise

        return await _sent(record, person, new_id)
    except SignInRefusedError as exc:
        await mark_broken(connection, exc.message)
        return await _finish(
            record, Status.SENDING, maybe_sent=maybe_sent, attempts=record.attempts - 1
        )
    except RefusedError as exc:
        return await _finish(record, Status.FAILED, error=exc.message)
    except UnavailableError as exc:
        return await _try_later(
            record, exc.message, maybe_sent=maybe_sent, wait=exc.retry_after or 0
        )
    except UnclearError as exc:
        return await _try_later(
            record, exc.message, maybe_sent=maybe_sent, wait=_UNCLEAR_WAIT
        )
    except Exception:  # noqa: BLE001 - it may have been saved, so look first next time
        logger.exception("crm record broke record=%s", record.pk)
        return await _try_later(
            record, "Something went wrong.", maybe_sent=True, wait=_UNCLEAR_WAIT
        )


@atomic_core
def _claim(*, record_id) -> CrmRecord | None:
    now = timezone.now()
    record = (
        CrmRecord.objects.select_for_update(of=("self",), skip_locked=True)
        .filter(
            pk=record_id,
            status=Status.SENDING,
            connection__status=CrmConnection.Status.CONNECTED,
        )
        .filter(Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now))
        .filter(Q(claimed_until__isnull=True) | Q(claimed_until__lte=now))
        .select_related(
            "connection__organisation",
            "person",
            "interaction__customer",
            "interaction__assigned_user",
        )
        .first()
    )
    if record is None:
        return None
    if record.claimed_until is not None:
        # The last worker stopped part-way through.
        record.maybe_sent = True

    record.claimed_until = now + _CLAIM
    record.attempts += 1
    record.save(update_fields=["claimed_until", "attempts", "maybe_sent", "updated_at"])

    return record


@atomic_core
def _whose(*, record: CrmRecord) -> tuple[CrmPerson | None, bool]:
    interaction = record.interaction
    if interaction.customer_id:
        people = list(
            CrmPerson.objects.filter(
                connection=record.connection, customer_id=interaction.customer_id
            )[:2]
        )
        if len(people) == 1:
            return people[0], False

    match = recognise_now(record.organisation_id, customer_number(interaction))
    # Two Kora customers can share one CRM person; that is still one person.
    return match.person, match.several and match.person is None


async def _add_person(provider, secret: dict, record: CrmRecord) -> CrmPerson | None:
    number = customer_number(record.interaction)
    if not number:
        return None

    customer = record.interaction.customer
    name = (customer.display_name if customer else "") or number
    person = await provider.add_person(secret, name=name, phone=number)

    return await _keep_person(connection=record.connection, person=person)


@atomic_core
def _keep_person(*, connection: CrmConnection, person) -> CrmPerson:
    save_people(connection, [person])
    return CrmPerson.objects.get(connection=connection, outside_id=person.outside_id)


async def _sent(record: CrmRecord, person: CrmPerson, outside_id: str) -> str:
    now = timezone.now()
    await CrmConnection.objects.filter(pk=record.connection_id).aupdate(
        last_logged_at=now
    )

    return await _finish(
        record,
        Status.SENT,
        person=person,
        outside_id=outside_id[:80],
        maybe_sent=False,
        next_attempt_at=None,
        sent_at=now,
    )


async def _try_later(record, error: str, *, maybe_sent: bool, wait: int) -> str:
    if record.attempts > len(_WAITS):
        status = Status.CHECK if maybe_sent else Status.FAILED
        return await _finish(record, status, error=error, maybe_sent=maybe_sent)

    seconds = max(wait, _WAITS[record.attempts - 1])
    return await _finish(
        record,
        Status.SENDING,
        error=error,
        maybe_sent=maybe_sent,
        next_attempt_at=timezone.now() + timedelta(seconds=seconds),
    )


async def _finish(record: CrmRecord, status: str, *, error="", **changes) -> str:
    """Record the outcome, unless another worker has taken over since."""

    await CrmRecord.objects.filter(
        pk=record.pk, claimed_until=record.claimed_until
    ).aupdate(
        status=status,
        error=error[:255],
        claimed_until=None,
        updated_at=timezone.now(),
        **changes,
    )
    return status


# --- What the CRM shows ----------------------------------------------------------


async def conversation_of(interaction: Interaction) -> Conversation:
    """The note written into the CRM for a finished conversation.

    Secrets are removed. The link back to Kora is also how the note is found again.
    """

    is_call = interaction.channel == Interaction.Channel.VOICE
    inbound = interaction.direction == Interaction.Direction.INBOUND
    answered = interaction.answered_at is not None or (
        interaction.status == Interaction.Status.COMPLETED
    )
    started = (
        interaction.answered_at or interaction.started_at or interaction.created_at
    )
    seconds = 0

    if answered and interaction.ended_at:
        seconds = max(0, int((interaction.ended_at - started).total_seconds()))

    link = f"{settings.FRONTEND_URL.rstrip('/')}/app/interactions/{interaction.pk}"
    lines = [await _what_happened(interaction, answered)]

    if is_call and answered:
        lines.append(f"Length: {seconds // 60} min {seconds % 60} sec")

    colleague = interaction.assigned_user
    if colleague is not None:
        lines.append(f"Handled by: {colleague.full_name or 'a colleague'}")

    lines.append(f"Open in Kora: {link}")
    what = "call" if is_call else "WhatsApp chat"
    title = f"{'Incoming' if inbound else 'Outgoing'} {what}"

    return Conversation(
        is_call=is_call,
        title=title if answered else f"{title}, not answered",
        body=remove_secrets("\n".join(lines[:-1])) + "\n" + lines[-1],
        link=link,
        inbound=inbound,
        answered=answered,
        started_at=started,
        seconds=seconds,
        from_number=interaction.from_number,
        to_number=interaction.to_number,
    )


async def _what_happened(interaction: Interaction, answered: bool) -> str:
    row = await (
        InteractionSummary.objects.filter(interaction=interaction)
        .exclude(review_status=InteractionSummary.ReviewStatus.REJECTED)
        .exclude(executive_summary="", summary="")
        .order_by("-version")
        .afirst()
    )
    if row is not None:
        return row.executive_summary or row.summary

    return "No summary for this conversation." if answered else "Nobody answered."


# --- When a person helps ---------------------------------------------------------


@atomic_core
def try_again(*, organisation_id, record_id, person_id=None) -> CrmRecord:
    """Send it again, to ``person_id`` when someone has chosen a person."""

    record = (
        CrmRecord.objects.select_for_update(of=("self",))
        .select_related("connection", "person", "interaction")
        .filter(pk=record_id, organisation_id=organisation_id)
        .first()
    )
    if record is None:
        raise NotFoundError("This conversation isn't waiting for your CRM.")
    if record.status in {Status.SENT, Status.SENDING}:
        raise ValidationError("This conversation has already been dealt with.")

    if person_id is not None:
        record.person = CrmPerson.objects.filter(
            pk=person_id, connection_id=record.connection_id
        ).first()
        if record.person is None:
            raise NotFoundError("That person is no longer in your CRM.")

    record.status = Status.SENDING
    record.error = ""
    record.attempts = 0
    record.next_attempt_at = None
    record.save()

    return record
