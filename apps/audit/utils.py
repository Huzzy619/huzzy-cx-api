"""Small helpers for audit HTTP views."""

from uuid import UUID

from apps.identity.models import User


def page_bounds(page: int, page_size: int) -> tuple[int, int, int]:
    size = min(max(page_size, 1), 100)
    number = max(page, 1)
    return number, size, (number - 1) * size


async def actor_labels(actor_ids: set[str]) -> dict[str, str]:
    uuids: list[UUID] = []
    for value in actor_ids:
        if not value:
            continue
        try:
            uuids.append(UUID(str(value)))
        except TypeError, ValueError:
            continue
    if not uuids:
        return {}
    labels: dict[str, str] = {}
    async for user in User.objects.filter(id__in=uuids).only(
        "id", "email", "full_name"
    ):
        labels[str(user.id)] = (
            (user.full_name or "").strip() or user.email or str(user.id)
        )
    return labels
