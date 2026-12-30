"""Database access for the home page demo."""

from datetime import datetime

from django.db import connection
from django.db.models import QuerySet

from apps.common.base_repository import BaseRepository
from apps.public_demo.models import DemoAgent, DemoCall
from apps.voice_agents.models import VoiceAgent, VoiceAgentVersion

# The demo's own workspace. Agents anywhere else are never offered to visitors.
DEMO_WORKSPACE_SLUG = "kora-home-page-demo"


class DemoAgentRepository(BaseRepository[DemoAgent]):
    model = DemoAgent

    def published(self) -> QuerySet[DemoAgent]:
        """Shown agents of the demo workspace that have a published version."""

        return self.model.objects.filter(
            is_active=True,
            voice_agent__organisation__slug=DEMO_WORKSPACE_SLUG,
            voice_agent__archived_at__isnull=True,
            voice_agent__status=VoiceAgent.Status.ACTIVE,
            voice_agent__active_version__status=VoiceAgentVersion.Status.PUBLISHED,
        ).select_related("voice_agent__active_version")


class DemoCallRepository(BaseRepository[DemoCall]):
    model = DemoCall

    def lock_limits(self) -> None:
        """Hold until the transaction ends, so two visitors can't both take the
        last place."""

        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                ["public-demo-limits"],
            )

    def open(self) -> QuerySet[DemoCall]:
        return self.model.objects.filter(ended_at__isnull=True)

    def counted_since(self, since: datetime) -> QuerySet[DemoCall]:
        """Calls that use up a limit: all but those we failed to start."""

        return self.model.objects.filter(started_at__gte=since).exclude(
            end_reason=DemoCall.EndReason.NOT_STARTED
        )

    def with_text_before(self, cutoff: datetime) -> QuerySet[DemoCall]:
        return self.model.objects.filter(
            text_deleted_at__isnull=True, started_at__lt=cutoff
        ).order_by("started_at")

    async def close(self, call_id, *, reason: str, at: datetime) -> bool:
        """Mark the call ended. False when it already was."""

        closed = (
            await self.open()
            .filter(pk=call_id)
            .aupdate(ended_at=at, end_reason=reason, updated_at=at)
        )
        return closed > 0


demo_agent_repository = DemoAgentRepository()
demo_call_repository = DemoCallRepository()
