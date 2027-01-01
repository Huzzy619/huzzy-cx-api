"""Signing a business in to its CRM, and keeping it signed in.

Kora is registered with each CRM once. The business then signs in on the CRM's
own page, so nobody types a password or key into Kora.
"""

import asyncio
import secrets
from datetime import timedelta

from django.conf import settings
from django.core import signing
from django.utils import timezone

from apps.audit.models import record_audit_event
from apps.common.cache import cache
from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.common.outside import DeliveryError, SignInRefusedError, UnavailableError
from apps.connections.models import CrmConnection
from apps.connections.providers import PROVIDERS
from apps.connections.providers.base import CrmProvider, SignIn
from apps.integrations.services.security.vault import (
    aload_secret,
    delete_secret,
    store_secret,
)
from apps.organisations.models import Organisation

_SALT = "crm-sign-in"
_TIME_TO_SIGN_IN = 15 * 60
# Renew a little early, so a token never runs out half-way through.
_EARLY = timedelta(minutes=3)


def return_address() -> str:
    """Where the CRM sends people back to. Registered with each CRM."""

    return f"{settings.FRONTEND_URL.rstrip('/')}/app/settings/integrations/crm"


def start_sign_in(*, organisation_id, user_id, provider: str) -> str:
    crm = _ready(provider)
    state = signing.dumps(
        [str(organisation_id), str(user_id), provider, secrets.token_urlsafe(16)],
        salt=_SALT,
    )
    return crm.sign_in_url(state=state, return_to=return_address())


async def finish_sign_in(*, organisation_id, user_id, answer: dict) -> CrmConnection:
    provider = await _who_started(organisation_id, user_id, answer)

    if answer.get("error") or not answer.get("code"):
        raise ValidationError("The sign-in was cancelled. Nothing was connected.")

    try:
        signed_in = await _ready(provider).finish_sign_in(
            answer=answer, return_to=return_address()
        )
    except DeliveryError as exc:
        raise ValidationError(exc.message) from exc

    return await _save(
        organisation_id=organisation_id,
        user_id=user_id,
        provider=provider,
        signed_in=signed_in,
    )


async def _who_started(organisation_id, user_id, answer: dict) -> str:
    """Only the person who began a sign-in can finish it, once, for that workspace."""

    refused = ValidationError("This sign-in has expired. Start again.")
    state = str(answer.get("state") or "")

    try:
        started_in, started_by, provider, once = signing.loads(
            state, salt=_SALT, max_age=_TIME_TO_SIGN_IN
        )
    except (signing.BadSignature, ValueError) as exc:
        raise refused from exc

    if (started_in, started_by) != (str(organisation_id), str(user_id)):
        raise refused
    if not await cache.aadd(f"crm-sign-in:{once}", 1, timeout=_TIME_TO_SIGN_IN):
        raise refused

    return provider


def _ready(provider: str) -> CrmProvider:
    crm = PROVIDERS.get(provider)
    if crm is None or not crm.is_ready():
        raise ValidationError("This CRM can't be connected yet.")

    return crm


@atomic_core
def _save(*, organisation_id, user_id, provider: str, signed_in: SignIn):
    organisation = Organisation.objects.select_for_update().get(pk=organisation_id)
    current = CrmConnection.objects.filter(organisation=organisation).first()
    if current is not None and (current.provider, current.account_id) != (
        provider,
        signed_in.account_id,
    ):
        raise ValidationError(
            f"{current.get_provider_display()} ({current.account_name}) is connected. "
            "Disconnect it before connecting another account."
        )

    connection = current or CrmConnection(
        organisation=organisation,
        provider=provider,
        account_id=signed_in.account_id,
        log_from=timezone.now(),
    )

    old_ref = connection.vault_secret_ref
    connection.account_name = signed_in.account_name[:255]
    connection.vault_secret_ref = store_secret(
        organisation=organisation, payload=signed_in.secret
    )
    connection.token_expires_at = signed_in.expires_at
    connection.status = CrmConnection.Status.CONNECTED
    connection.last_error = ""
    connection.connected_by_id = user_id
    connection.save()
    delete_secret(organisation_id=organisation_id, ref=old_ref)
    _audit(organisation, user_id, "crm.connected", connection)

    return connection


@atomic_core
def change_switches(*, organisation_id, user_id, changes: dict) -> CrmConnection:
    connection = _own(organisation_id)
    if changes.get("log_conversations") and not connection.log_conversations:
        # Conversations from while it was off stay out.
        connection.log_from = timezone.now()

    for name, value in changes.items():
        setattr(connection, name, value)

    connection.save()
    _audit(connection.organisation, user_id, "crm.changed", connection, **changes)

    return connection


@atomic_core
def disconnect(*, organisation_id, user_id) -> None:
    """Forget the sign-in and the address book. Customers and the CRM stay as is."""

    connection = _own(organisation_id)
    _audit(connection.organisation, user_id, "crm.disconnected", connection)
    delete_secret(organisation_id=organisation_id, ref=connection.vault_secret_ref)
    connection.delete()


def _own(organisation_id) -> CrmConnection:
    connection = (
        CrmConnection.objects.select_for_update(of=("self",))
        .select_related("organisation")
        .filter(organisation_id=organisation_id)
        .first()
    )
    if connection is None:
        raise NotFoundError("No CRM is connected.")

    return connection


def _audit(organisation, user_id, action: str, connection, **metadata) -> None:
    record_audit_event(
        organisation=organisation,
        actor_type="user",
        actor_id=str(user_id),
        action=action,
        resource_type="crm_connection",
        resource_id=str(connection.pk),
        metadata={"provider": connection.provider, **metadata},
    )


# --- Staying signed in ---------------------------------------------------------


async def current_secret(connection_id) -> dict:
    """The sign-in to use now, renewed first when it is about to run out."""

    for _ in range(20):
        connection = await CrmConnection.objects.aget(pk=connection_id)
        expires = connection.token_expires_at
        if expires and expires - _EARLY > timezone.now():
            return await _load(connection)

        # One worker renews; the others wait for the result.
        if await cache.aadd(f"crm-renew:{connection_id}", 1, timeout=60):
            try:
                return await _renew(connection)
            finally:
                await cache.adelete(f"crm-renew:{connection_id}")

        await asyncio.sleep(0.5)

    raise UnavailableError("The sign-in is still being renewed.")


async def _load(connection: CrmConnection) -> dict:
    try:
        return await aload_secret(
            organisation_id=connection.organisation_id, ref=connection.vault_secret_ref
        )
    except NotFoundError as exc:
        raise SignInRefusedError("The saved sign-in can't be read.") from exc


async def _renew(connection: CrmConnection) -> dict:
    renewed = await PROVIDERS[connection.provider].renew(await _load(connection))
    await _keep(connection_id=connection.pk, renewed=renewed)
    return renewed.secret


@atomic_core
def _keep(*, connection_id, renewed: SignIn) -> None:
    connection = (
        CrmConnection.objects.select_for_update(of=("self",))
        .select_related("organisation")
        .filter(pk=connection_id)
        .first()
    )
    if connection is None:
        return  # Disconnected meanwhile.

    old_ref = connection.vault_secret_ref
    connection.vault_secret_ref = store_secret(
        organisation=connection.organisation, payload=renewed.secret
    )
    connection.token_expires_at = renewed.expires_at
    connection.save(
        update_fields=["vault_secret_ref", "token_expires_at", "updated_at"]
    )
    delete_secret(organisation_id=connection.organisation_id, ref=old_ref)
