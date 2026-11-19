"""Notification inbox and dispatch schemas."""

from datetime import datetime
from uuid import UUID

from ninja import Schema


class InboxOut(Schema):
    id: UUID
    title: str
    body: str
    payload: dict
    read_at: datetime | None
    created_at: datetime


class PreferenceIn(Schema):
    sms_opt_out: bool = False
    email_opt_out: bool = False
    quiet_start: str | None = None
    quiet_end: str | None = None


class PreferenceOut(Schema):
    sms_opt_out: bool
    email_opt_out: bool
    quiet_start: str | None
    quiet_end: str | None


class DispatchIn(Schema):
    inbox_item_id: UUID
    organisation_id: UUID
