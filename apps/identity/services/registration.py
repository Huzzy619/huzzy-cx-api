"""Organisation bootstrap for a new owner."""

from __future__ import annotations

import re
from typing import Any

from asgiref.sync import sync_to_async
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.text import slugify
from ninja.errors import HttpError

from apps.common.base_service import BaseService
from apps.identity.models import OrganisationMembership, User
from apps.identity.repositories import membership_repository, user_repository
from apps.identity.services.session import session_or_mfa
from apps.organisations.models import Organisation
from apps.organisations.repositories import organisation_repository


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


def _unique_slug(name: str) -> str:
    base = (slugify(name) or "workspace")[:80]
    candidate = base
    suffix = 2
    while organisation_repository.slug_taken(candidate):
        extra = f"-{suffix}"
        candidate = f"{base[: 100 - len(extra)]}{extra}"
        suffix += 1
    return candidate


def register_organisation(
    request,
    *,
    email: str,
    password: str,
    full_name: str,
    organisation_name: str,
    phone_number: str | None = None,
    country_code: str = "NG",
) -> dict:
    require_strong_password(password)
    if not full_name.strip() or not organisation_name.strip():
        raise HttpError(422, "Name is required.")
    normalised = User.objects.normalize_email(email).lower()
    if user_repository.email_taken(normalised):
        raise HttpError(409, "An account with this email already exists.")
    country = (country_code or "NG").upper()[:2]
    if len(country) != 2:
        country = "NG"
    try:
        with transaction.atomic():
            user = user_repository.create_user(
                email=normalised,
                password=password,
                full_name=full_name.strip(),
                phone_number=(phone_number or "").strip() or None,
            )
            organisation = organisation_repository.create(
                name=organisation_name.strip(),
                slug=_unique_slug(organisation_name),
                country_code=country,
                status=Organisation.Status.ACTIVE,
            )
            membership = membership_repository.create(
                organisation=organisation,
                user=user,
                role=OrganisationMembership.Role.OWNER,
                status=OrganisationMembership.Status.ACTIVE,
                joined_at=timezone.now(),
            )
    except IntegrityError as exc:
        raise HttpError(409, "An account with this email already exists.") from exc
    return session_or_mfa(request, user, membership)


class RegisterOrganisationService(BaseService):
    def __init__(self, request, **fields: Any):
        self.request = request
        self.fields = fields

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        return await sync_to_async(register_organisation)(self.request, **self.fields)
