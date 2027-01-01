"""Read an interaction's messaging thread."""

from typing import Any

from apps.common.base_service import BaseService
from apps.messaging.repositories import message_repository


class ListInteractionMessagesService(BaseService):
    def __init__(self, *, organisation_id, interaction_id):
        self.organisation_id = organisation_id
        self.interaction_id = interaction_id

    async def process(self, *args: Any, **kwargs: Any) -> list[dict]:
        rows = await message_repository.for_interaction(
            organisation_id=self.organisation_id,
            interaction_id=self.interaction_id,
        )
        return [
            {
                "id": r.id,
                "interaction_id": r.interaction_id,
                "direction": r.direction,
                "body": r.body,
                "status": r.status,
                "provider_message_id": r.provider_message_id,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
