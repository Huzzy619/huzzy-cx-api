"""Which conversations need indexing, and indexing them (ASK-CI-31).

A conversation is ready once it has finished and its enrichment is done (or
stuck), or, for chats that never formally close, once it has been quiet for
a while. It needs indexing when it never was, or when its summary or messages
changed since. The post-call workflow indexes voice calls straight away; the
one-minute sweep catches everything else, and the backfill command uses the
same rules for older conversations.
"""

import logging
from datetime import datetime, timedelta

from django.db.models import F, Max, Q
from django.utils import timezone

from apps.assistant.index.writer import index_interaction
from apps.assistant.tools.freshness import PROCESSING
from apps.interactions.analytics.metrics import FINISHED
from apps.interactions.models import Interaction
from apps.public_demo.origin import DEMO_CALL_PREFIX

logger = logging.getLogger(__name__)

QUIET = timedelta(minutes=10)  # a chat with no message for this long
STUCK = timedelta(minutes=30)  # enrichment that never finished
RECENT = timedelta(days=2)  # what the sweep looks at


def _ready(now: datetime) -> Q:
    enriched = ~Q(ai_enrichment_status__in=PROCESSING) | Q(ended_at__lt=now - STUCK)
    finished = Q(status__in=FINISHED) & enriched
    quiet_chat = ~Q(channel=Interaction.Channel.VOICE) & Q(last_message__lt=now - QUIET)

    return finished | quiet_chat


def _stale() -> Q:
    return (
        Q(indexed_at__isnull=True)
        | Q(last_summary__gt=F("indexed_at"))
        | Q(last_message__gt=F("indexed_at"))
    )


def candidates(*, since: datetime | None, organisation_id=None):
    now = timezone.now()
    is_sample = Q(metadata__has_key="is_sample") & Q(metadata__is_sample=True)
    qs = (
        Interaction.objects.exclude(is_sample)
        # What visitors say on the home page is never searched.
        .exclude(is_simulation=True, provider_call_id__startswith=DEMO_CALL_PREFIX)
        .annotate(
            last_message=Max("messages__created_at"),
            last_summary=Max("summaries__updated_at"),
        )
        .filter(_ready(now))
        .filter(_stale())
    )

    if since is not None:
        qs = qs.filter(Q(started_at__gte=since) | Q(created_at__gte=since))
    if organisation_id:
        qs = qs.filter(organisation_id=organisation_id)

    return qs.order_by("-created_at")


async def index_pending(
    *, limit: int, since: datetime | None, organisation_id=None
) -> dict:
    """Index up to ``limit`` conversations that need it, newest first."""

    done = failed = 0
    rows = candidates(since=since, organisation_id=organisation_id).values_list(
        "id", "organisation_id"
    )
    async for interaction_id, org in rows[:limit]:
        try:
            await index_interaction(interaction_id=interaction_id, organisation_id=org)
            done += 1
        except Exception:
            failed += 1
            logger.exception("indexing failed interaction=%s", interaction_id)

    return {"indexed": done, "failed": failed}


async def mark_for_reindex(*, since: datetime, organisation_id=None) -> int:
    """Index these conversations again, e.g. after the chunk format changed:
    they become pending, and the sweep or the backfill picks them up."""

    qs = Interaction.objects.filter(
        Q(started_at__gte=since) | Q(created_at__gte=since), indexed_at__isnull=False
    )

    if organisation_id:
        qs = qs.filter(organisation_id=organisation_id)

    return await qs.aupdate(indexed_at=None)


async def index_recent(limit: int = 50) -> dict:
    return await index_pending(limit=limit, since=timezone.now() - RECENT)
