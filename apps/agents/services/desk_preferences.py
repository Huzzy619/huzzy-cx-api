"""Desk density preferences and attachment uploads for the signed-in agent (S21)."""

from collections.abc import Callable
from typing import Any

from apps.agents.models import DeskPreference
from apps.agents.repositories import desk_preference_repository
from apps.agents.services.desk_messaging import _interaction
from apps.common.base_service import BaseService
from apps.common.exceptions import ValidationError
from apps.messaging.services.attachments.desk_uploads import LIMITS, create_upload

CHANNEL_DEFAULTS = {"whatsapp": "compact", "voice": "comfortable"}


def _prefs(row: DeskPreference | None) -> dict:
    return {
        "density": (row.density or None) if row else None,
        "channel_defaults": CHANNEL_DEFAULTS,
    }


class GetDeskPreferencesService(BaseService):
    def __init__(self, *, user_id):
        self.user_id = user_id

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        return _prefs(await desk_preference_repository.for_user(self.user_id))


class UpdateDeskPreferencesService(BaseService):
    def __init__(self, *, user_id, density: str | None):
        self.user_id = user_id
        self.density = density

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        row = await desk_preference_repository.set_density(
            user_id=self.user_id, density=self.density or ""
        )
        return _prefs(row)


class UploadDeskAttachmentService(BaseService):
    """Upload a photo (JPEG/PNG, 5 MB) or PDF (16 MB) to send in this conversation."""

    def __init__(
        self,
        *,
        organisation_id,
        interaction_id,
        user_id,
        size: int | None,
        read_content: Callable[[], bytes],
        filename: str,
    ):
        self.organisation_id = organisation_id
        self.interaction_id = interaction_id
        self.user_id = user_id
        self.size = size
        self.read_content = read_content
        self.filename = filename

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        await _interaction(self.organisation_id, self.interaction_id)

        if (self.size or 0) > max(LIMITS.values()):
            raise ValidationError("That file is too large.")

        upload = await create_upload(
            organisation_id=self.organisation_id,
            interaction_id=self.interaction_id,
            user_id=self.user_id,
            content=self.read_content(),
            filename=self.filename,
        )

        return {
            "upload_id": upload.upload_id,
            "kind": upload.kind,
            "mime_type": upload.mime_type,
            "size_bytes": upload.size_bytes,
            "filename": upload.filename,
        }
