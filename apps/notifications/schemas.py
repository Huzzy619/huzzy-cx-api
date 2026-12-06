"""Notification inbox and dispatch schemas."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from ninja import Field, Schema


class InboxOut(Schema):
    id: UUID
    title: str
    body: str
    payload: dict
    read_at: datetime | None
    created_at: datetime


class MarkAllReadOut(Schema):
    marked: int


class PreferenceIn(Schema):
    sms_opt_out: bool = False
    email_opt_out: bool = False
    # None = leave unchanged (web's form predates these fields).
    push_opt_out: bool | None = None
    lock_screen_details: bool | None = None
    queue_live_activity: bool | None = None
    quiet_start: str | None = None
    quiet_end: str | None = None


class PreferenceOut(Schema):
    sms_opt_out: bool
    email_opt_out: bool
    push_opt_out: bool
    lock_screen_details: bool
    queue_live_activity: bool = False
    push_devices: int
    quiet_start: str | None
    quiet_end: str | None


class DispatchIn(Schema):
    inbox_item_id: UUID
    organisation_id: UUID


class PushDeviceIn(Schema):
    token: str = Field(min_length=8, max_length=4096)
    # "apns_voip" = the iPhone's PushKit token, used only to ring voice offers (M08).
    # "live_activity" = the iPhone's push-to-start token (queue Live Activities, M12).
    token_kind: Literal["fcm", "apns_voip", "live_activity"] = "fcm"
    # iOS sends its APNs token; the server swaps it for an FCM token (APNs bridge).
    native_kind: Literal["fcm", "apns"] = "fcm"
    bundle_id: str = Field(default="", max_length=200)
    app_environment: Literal["development", "staging", "production"]
    locale: str = Field(default="", max_length=20)


class PushDeviceOut(Schema):
    id: UUID
    platform: str
    token_kind: str
    app_environment: str
    enabled: bool
    last_registered_at: datetime


class PushTestOut(Schema):
    sent: int
    provider: str


class LiveActivityTokenIn(Schema):
    """A running activity's update token, sent by the iPhone once it starts (M12)."""

    token: str = Field(min_length=8, max_length=4096)


class LiveActivityOut(Schema):
    id: str
    status: str
