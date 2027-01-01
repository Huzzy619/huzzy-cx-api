"""Public lead capture (S34 · ACT-52): rate-limited, honeypot, server validation."""

from typing import Literal

from django.conf import settings
from ninja import Router, Schema
from ninja.errors import HttpError
from pydantic import EmailStr, Field

from apps.common.exceptions import RateLimitedError
from apps.common.request_meta import request_meta
from apps.identity.services.sign_in import throttle
from apps.leads.services import create_lead

router = Router(tags=["public"], auth=None)

LEAD_WINDOW_SECONDS = 3600


class LeadInput(Schema):
    name: str = Field(min_length=1, max_length=120)
    email: EmailStr
    company: str = Field(default="", max_length=160)
    role: str = Field(default="", max_length=120)
    phone: str = Field(default="", max_length=40)
    team_size: str = Field(default="", max_length=40)
    message: str = Field(default="", max_length=4000)
    source: Literal["contact", "book_demo"]
    # Honeypot: hidden from people, filled by bots.
    website: str = Field(default="", max_length=200)


class LeadAccepted(Schema):
    # Leads hold PII: the response never echoes them back.
    received: bool
    next_step: str


@router.post("/public/leads", response={201: LeadAccepted})
async def post_lead(request, payload: LeadInput):
    """Save a "talk to us" request.

    A filled ``website`` field means a bot, because people never see that field.

    Used by: web Contact (/contact).
    """

    if payload.website.strip():
        raise HttpError(400, "Your request could not be sent.")
    if not payload.name.strip():
        raise HttpError(422, "Name is required.")

    ip = request_meta(request).ip or None
    if ip:
        try:
            await throttle.hit(
                f"public-lead-ip:{ip}",
                limit=int(getattr(settings, "PUBLIC_LEAD_RATE_LIMIT", 5)),
                window=LEAD_WINDOW_SECONDS,
            )
        except RateLimitedError as exc:
            raise HttpError(429, exc.message) from exc

    data = payload.dict(exclude={"website"})
    data = {k: (v.strip() if isinstance(v, str) else v) for k, v in data.items()}
    await create_lead(data=data, ip=ip)

    return 201, {
        "received": True,
        "next_step": "We'll reply within one business day.",
    }
