"""One definition of a sample row (ACT-32), shared by lists, exports and metrics."""

from django.db.models import Q

# exclude(metadata__is_sample=True) alone drops rows without the key (SQL NULL).
SAMPLE_Q = Q(metadata__has_key="is_sample") & Q(metadata__is_sample=True)


def is_sample_row(interaction) -> bool:
    return bool((interaction.metadata or {}).get("is_sample"))
