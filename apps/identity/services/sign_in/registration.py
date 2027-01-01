"""Organisation bootstrap for a new owner."""

import logging
import re
from typing import Any

from asgiref.sync import sync_to_async
from django.contrib.auth.hashers import make_password
from django.db import IntegrityError
from django.utils import timezone
from django.utils.text import slugify
from ninja.errors import HttpError

from apps.common.base_service import BaseService
from apps.common.db import atomic_core
from apps.common.exceptions import KoraError
from apps.common.request_meta import request_meta
from apps.contact_centres.services.centres import create_contact_centre, create_queue
from apps.identity.models import OrganisationMembership, User
from apps.identity.repositories import user_repository
from apps.identity.services.sign_in.limits import count_signup
from apps.identity.services.sign_in.session import session_or_mfa
from apps.organisations.models import Organisation

logger = logging.getLogger(__name__)


def _password_is_strong(password: str) -> bool:
    return bool(
        len(password) >= 8
        and re.search(r"[A-Z]", password)
        and re.search(r"[a-z]", password)
        and re.search(r"\d", password)
        and re.search(r"[^A-Za-z0-9]", password)
    )


def require_strong_password(password: str) -> None:
    if not _password_is_strong(password):
        raise HttpError(422, "Password does not meet the strength requirements.")


async def hash_password(raw_password: str) -> str:
    """Hash off the event loop. Django has no async ``set_password``."""

    return await sync_to_async(make_password, thread_sensitive=False)(raw_password)


def _unique_slug(name: str) -> str:
    base = (slugify(name) or "workspace")[:80]
    candidate = base
    suffix = 2

    while Organisation.objects.filter(slug=candidate).exists():
        extra = f"-{suffix}"
        candidate = f"{base[: 100 - len(extra)]}{extra}"
        suffix += 1

    return candidate


@atomic_core
def _bootstrap_organisation(
    *,
    email: str,
    password_hash: str,
    full_name: str,
    phone_number: str | None,
    organisation_name: str,
    country: str,
) -> tuple[User, OrganisationMembership]:
    user = User(
        email=email,
        password=password_hash,
        full_name=full_name,
        phone_number=phone_number,
    )

    user.save()

    organisation = Organisation.objects.create(
        name=organisation_name,
        slug=_unique_slug(organisation_name),
        country_code=country,
        status=Organisation.Status.ACTIVE,
        billing_email=email,
    )

    membership = OrganisationMembership.objects.create(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.OWNER,
        status=OrganisationMembership.Status.ACTIVE,
        joined_at=timezone.now(),
    )

    # Seed a default centre + queue so telephony, agents and campaigns
    # are usable without a separate API call.
    centre = create_contact_centre(
        organisation=organisation,
        name="Main contact centre",
        timezone=organisation.default_timezone or "Africa/Lagos",
    )

    create_queue(
        organisation=organisation,
        contact_centre=centre,
        name="General",
        routing_strategy="round_robin",
        max_wait_seconds=60,
    )

    # Local/CI only: seed Mockoon OpenAPI when enterprise mock is enabled.
    try:
        from apps.integrations.services.seed import seed_demo_openapi_source

        seed_demo_openapi_source(organisation)
    except Exception:  # noqa: BLE001
        logger.warning(
            "demo integration seed failed org=%s",
            organisation.id,
            exc_info=True,
        )

    return user, membership


def _normalise_email(email: str) -> str:
    from apps.identity.models import UserManager

    return UserManager().normalize_email(email).lower()


async def email_available(email: str) -> bool:
    """True when no account uses this address (case-insensitive)."""

    return not await user_repository.aemail_taken(_normalise_email(email))


async def register_organisation(
    request,
    *,
    email: str,
    password: str,
    full_name: str,
    organisation_name: str,
    phone_number: str | None = None,
    country_code: str = "NG",
) -> dict:
    """Create an organisation with its owner and sign them in.

    The email is checked first for a clear message, and the database's unique rule
    catches two sign-ups at once. Billing setup and the verification email may fail
    without losing the new account.
    """

    require_strong_password(password)

    if not full_name.strip() or not organisation_name.strip():
        raise HttpError(422, "Name is required.")

    normalised = _normalise_email(email)
    if await user_repository.aemail_taken(normalised):
        raise HttpError(409, "An account with this email already exists.")

    country = (country_code or "NG").upper()[:2]
    if len(country) != 2:
        country = "NG"

    try:
        user, membership = await _bootstrap_organisation(
            email=normalised,
            password_hash=await hash_password(password),
            full_name=full_name.strip(),
            phone_number=(phone_number or "").strip() or None,
            organisation_name=organisation_name.strip(),
            country=country,
        )
    except IntegrityError as exc:
        raise HttpError(409, "An account with this email already exists.") from exc

    # Link Lago billing in the background so the owner never has to press
    # "provision": the wallet exists before their first top-up. A broker or
    # Lago outage must not fail signup — top-up retries via
    # ``ensure_billing_link``.
    try:
        from workers.billing_tasks import provision_billing_link

        await sync_to_async(provision_billing_link.delay, thread_sensitive=False)(
            str(membership.organisation_id)
        )
    except Exception:  # noqa: BLE001
        logger.warning(
            "billing provisioning not enqueued org=%s",
            membership.organisation_id,
            exc_info=True,
        )

    from apps.identity.services.sign_in.recovery import send_email_verification

    try:
        await send_email_verification(request, user)
    except KoraError:
        logger.warning("verification email not sent user_id=%s", user.id)

    return await session_or_mfa(request_meta(request), user, membership)


class RegisterOrganisationService(BaseService):
    def __init__(self, request, **fields: Any):
        self.request = request
        self.fields = fields

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        await count_signup(request_meta(self.request).ip)
        return await register_organisation(self.request, **self.fields)


class CheckEmailAvailabilityService(BaseService):
    def __init__(self, request, *, email: str):
        self.request = request
        self.email = email

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        await count_signup(request_meta(self.request).ip)
        available = await email_available(self.email)
        return {
            "available": available,
            "detail": (
                "" if available else "An account with this email already exists."
            ),
        }
