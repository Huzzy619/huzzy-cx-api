"""Database access for each agent's desk layout choices."""

from apps.agents.models import DeskPreference
from apps.common.base_repository import BaseRepository


class DeskPreferenceRepository(BaseRepository[DeskPreference]):
    model = DeskPreference

    async def for_user(self, user_id) -> DeskPreference | None:
        return await self.afilter_first(user_id=user_id)

    async def set_density(self, *, user_id, density: str) -> DeskPreference:
        row, _ = await self.model.objects.aupdate_or_create(
            user_id=user_id, defaults={"density": density}
        )
        return row


desk_preference_repository = DeskPreferenceRepository()
