"""Keep the address book in step with the CRM.

Every few minutes Kora reads the people who changed. Once a day it reads
everyone, and drops people who are no longer in the CRM.
"""

import logging
import time
from datetime import timedelta

from django.utils import timezone

from apps.common.db import atomic_core
from apps.common.outside import (
    DeliveryError,
    RefusedError,
    SignInRefusedError,
    UnavailableError,
)
from apps.common.phone import normalise_phone
from apps.connections.models import CrmConnection, CrmPerson
from apps.connections.providers import PROVIDERS
from apps.connections.providers.base import Person
from apps.connections.services.outage import mark_broken
from apps.connections.services.sign_in import current_secret

logger = logging.getLogger(__name__)

_EVERYONE = timedelta(days=1)
# Read a little before the last time too: changes can show up late.
_OVERLAP = timedelta(minutes=5)
# Then the worker is given back and another task carries on.
_AT_A_TIME = 60.0


async def connections_to_read() -> list[str]:
    ids = CrmConnection.objects.filter(
        status=CrmConnection.Status.CONNECTED
    ).values_list("id", flat=True)
    return [str(pk) async for pk in ids]


async def read_people(connection_id) -> str:
    """Read for up to a minute. Returns "more" when there is more to read."""

    connection = await CrmConnection.objects.filter(
        pk=connection_id, status=CrmConnection.Status.CONNECTED
    ).afirst()
    if connection is None:
        return "not_connected"
    if connection.read_started_at is None:
        await _begin(connection, everyone=_due_everyone(connection))

    provider = PROVIDERS[connection.provider]
    finish_by = time.monotonic() + _AT_A_TIME

    try:
        while time.monotonic() < finish_by:
            since = None if connection.reading_everyone else connection.read_to
            page = await provider.people(
                await current_secret(connection.pk),
                since=since - _OVERLAP if since else None,
                cursor=connection.read_cursor,
            )
            if page.read_everyone:
                await _begin(connection, everyone=True)
                continue

            done = await _save_page(
                connection_id=connection.pk,
                started_at=connection.read_started_at,
                people=page.people,
                next_cursor=page.next_cursor,
            )
            if done:
                return "done"

            connection.read_cursor = page.next_cursor
    except SignInRefusedError as exc:
        await mark_broken(connection, exc.message)
        return "sign_in_refused"
    except RefusedError as exc:
        # Our place in the list may have expired, so start the read again.
        logger.warning("crm read refused connection=%s: %s", connection.pk, exc.message)
        await _begin(connection, everyone=connection.reading_everyone)
        return "refused"
    except (UnavailableError, DeliveryError) as exc:
        logger.info("crm read postponed connection=%s: %s", connection.pk, exc.message)
        return "later"

    return "more"


def _due_everyone(connection: CrmConnection) -> bool:
    last = connection.everyone_read_at
    return last is None or timezone.now() - last > _EVERYONE


async def _begin(connection: CrmConnection, *, everyone: bool) -> None:
    connection.read_started_at = timezone.now()
    connection.reading_everyone = everyone
    connection.read_cursor = ""
    await connection.asave(
        update_fields=[
            "read_started_at",
            "reading_everyone",
            "read_cursor",
            "updated_at",
        ]
    )


@atomic_core
def _save_page(
    *, connection_id, started_at, people: list[Person], next_cursor: str
) -> bool:
    """Save one page and our place. True when nothing is left to read."""

    connection = (
        CrmConnection.objects.select_for_update(of=("self",))
        .select_related("organisation")
        .filter(pk=connection_id, read_started_at=started_at)
        .first()
    )
    if connection is None:
        return True  # Disconnected, or another worker began again.

    save_people(connection, people)
    connection.read_cursor = next_cursor

    if not next_cursor:
        if connection.reading_everyone:
            connection.people.filter(updated_at__lt=started_at).delete()
            connection.everyone_read_at = started_at

        connection.read_to = started_at
        connection.read_started_at = None

    connection.save()
    return not next_cursor


def save_people(connection: CrmConnection, people: list[Person]) -> None:
    """Add or update entries. Call it inside a transaction."""

    country = connection.organisation.country_code or None
    now = timezone.now()
    rows = {
        person.outside_id: CrmPerson(
            organisation_id=connection.organisation_id,
            connection=connection,
            outside_id=person.outside_id,
            name=person.name[:200],
            email=person.email[:254],
            phones=_phones(person, country),
            owner_name=person.owner_name[:200],
            url=person.url if len(person.url) <= 512 else "",
            updated_at=now,
        )
        for person in people
    }

    CrmPerson.objects.bulk_create(
        rows.values(),
        update_conflicts=True,
        unique_fields=["connection", "outside_id"],
        update_fields=["name", "email", "phones", "owner_name", "url", "updated_at"],
    )


def _phones(person: Person, country: str | None) -> list[str]:
    phones = (normalise_phone(phone, country) for phone in person.phones)
    return list(dict.fromkeys(phone for phone in phones if phone))
