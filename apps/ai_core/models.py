"""What each AI job used and what it cost us."""

from django.db import models

from apps.common.models import BaseModel


class AiUsage(BaseModel):
    """The tokens one AI job used on one model."""

    # Empty for work that belongs to no organisation, such as the public demo.
    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="ai_usage",
        null=True,
        blank=True,
    )
    job = models.CharField(max_length=40)
    model = models.CharField(max_length=80)
    # Every input token, with the two kinds below included.
    input_tokens = models.PositiveIntegerField(default=0)
    # Read back from the provider's cache, at a tenth of the price or less.
    cached_tokens = models.PositiveIntegerField(default=0)
    # Stored in the cache for next time, at a small extra charge.
    cache_write_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    # Our cost, or empty when the model's price isn't known.
    cost_usd = models.DecimalField(
        max_digits=12, decimal_places=6, null=True, blank=True
    )

    class Meta(BaseModel.Meta):
        verbose_name = "AI usage"
        verbose_name_plural = "AI usage"
        indexes = [
            models.Index(fields=["created_at", "job"], name="ai_usage_created_job_idx"),
        ]
