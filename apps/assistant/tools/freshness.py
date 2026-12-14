"""How current an answer's data is (ASK-CI-50).

Figures count every conversation at once, but summaries, topics, sentiment
and search need enrichment, which runs after a conversation ends. Answers say
when they were read and how many conversations in range are still being
processed, so "today so far" is never mistaken for the whole day.
"""

from datetime import datetime

from django.utils import timezone

from apps.interactions.analytics import metrics
from apps.interactions.models import Interaction

PROCESSING = (
    Interaction.AIEnrichmentStatus.PENDING,
    Interaction.AIEnrichmentStatus.IN_PROGRESS,
)


async def freshness(organisation_id, frm: datetime, to: datetime, **flags) -> dict:
    rows = metrics._in_range(organisation_id, frm, to, **flags)
    processing = await rows.filter(ai_enrichment_status__in=PROCESSING).acount()
    return {"as_of": timezone.now().isoformat(), "still_processing": processing}
