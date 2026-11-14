from __future__ import annotations

from ninja import Schema
from pydantic import Field


class CloudSimPricing(Schema):
    enabled: bool
    org_flag: bool = False
    platform_enabled: bool = False
    credits_per_text_run: int
    credits_per_audio_run: int


class WhatsAppVoicePricing(Schema):
    enabled: bool
    org_flag: bool = False
    platform_enabled: bool = False
    credits_per_call: int = 40


class CreditsRead(Schema):
    balance: int
    cloud_simulations: CloudSimPricing
    whatsapp_voice: WhatsAppVoicePricing | None = None
    message: str
    lago_linked: bool = False
    pending_lago_top_up: bool = False
    dev_grant_allowed: bool = False
    checkout_url: str | None = None
    payment_reference: str | None = None


class CreditsTopUpInput(Schema):
    amount: int = Field(ge=1, le=1_000_000)
    idempotency_key: str = Field(min_length=1, max_length=255)


class ProvisionBillingInput(Schema):
    currency: str | None = Field(default=None, max_length=8)
    email: str = Field(default="", max_length=255)


class BillingStatusRead(Schema):
    lago_configured: bool
    lago_linked: bool
    external_customer_id: str | None = None
    currency: str
    balance: int
    dev_grant_allowed: bool
