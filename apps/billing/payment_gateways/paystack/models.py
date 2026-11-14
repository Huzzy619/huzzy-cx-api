"""Paystack API / webhook payload shapes."""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class PaystackTransactionData(BaseModel):
    authorization_url: str | None = None
    access_code: str | None = None
    reference: str | None = None


class PaystackMessage(BaseModel):
    message: str | None = None
    status: bool = False


class PaystackTransaction(PaystackMessage):
    data: PaystackTransactionData | None = None


class PaystackVerifyData(BaseModel):
    status: str | None = None
    amount: int = 0
    currency: str | None = None
    reference: str | None = None
    metadata: dict[str, Any] | None = None


class PaystackTransactionVerify(PaystackMessage):
    data: PaystackVerifyData | None = None


class PaystackEvents(str, Enum):
    TRANSACTION_CHARGE_SUCCESS = "charge.success"
    TRANSACTION_CHARGE_FAILED = "charge.failed"


class PaystackWebhookData(BaseModel):
    event: str
    data: dict[str, Any] | None = Field(default=None)
