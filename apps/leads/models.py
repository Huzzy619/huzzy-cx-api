"""Leads from the public Contact and Book demo forms (S34 · ACT-52)."""

from django.db import models

from apps.common.models import BaseModel


class Lead(BaseModel):
    class Source(models.TextChoices):
        CONTACT = "contact", "Contact"
        BOOK_DEMO = "book_demo", "Book demo"

    class Delivery(models.TextChoices):
        # The sales email was handed to the email queue.
        QUEUED = "queued", "Queued"
        # SALES_LEADS_EMAIL is unset: the lead is saved, nobody was emailed.
        NOT_CONFIGURED = "not_configured", "Not configured"
        FAILED = "failed", "Failed"

    name = models.CharField(max_length=120)
    email = models.EmailField(max_length=255)
    company = models.CharField(max_length=160, blank=True)
    role = models.CharField(max_length=120, blank=True)
    phone = models.CharField(max_length=40, blank=True)
    team_size = models.CharField(max_length=40, blank=True)
    message = models.TextField(blank=True)
    source = models.CharField(max_length=20, choices=Source.choices)
    delivery_status = models.CharField(max_length=20, choices=Delivery.choices)
    sales_message_log_id = models.UUIDField(null=True, blank=True)
    confirmation_message_log_id = models.UUIDField(null=True, blank=True)
    ip_hash = models.CharField(max_length=64, blank=True)

    class Meta(BaseModel.Meta):
        indexes = [models.Index(fields=["created_at"], name="lead_created_idx")]
