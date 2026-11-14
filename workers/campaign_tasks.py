"""Outbound dialling engine tasks.

``drive_outbound_dialling`` runs on the beat schedule: it reconciles stale dial
attempts, drains due callbacks and campaign contacts, and finalises campaigns.
``reconcile_dial_attempts`` is dispatched from interaction lifecycle events so a
DialAttempt only reaches connected/failed/abandoned/completed on a provider
outcome.
"""

from __future__ import annotations

from asgiref.sync import async_to_sync
from celery import shared_task

from apps.campaigns.services.dialler import (
    drive_dialling,
    reconcile_dial_for_interaction,
)


@shared_task(
    autoretry_for=(TimeoutError, ConnectionError),
    retry_backoff=True,
    retry_jitter=True,
    max_retries=4,
)
def drive_outbound_dialling() -> dict:
    summary = async_to_sync(drive_dialling)()
    return {
        "stale_reconciled": summary.stale_reconciled,
        "callbacks_dialed": summary.callbacks_dialed,
        "campaign_dials": summary.campaign_dials,
        "campaigns_completed": summary.campaigns_completed,
    }


@shared_task(
    autoretry_for=(TimeoutError, ConnectionError),
    retry_backoff=True,
    retry_jitter=True,
    max_retries=4,
)
def reconcile_dial_attempts(interaction_id: str, event_type: str) -> list[str] | None:
    from apps.interactions.models import Interaction

    if not Interaction.objects.filter(pk=interaction_id).exists():
        return None
    return reconcile_dial_for_interaction.sync(
        interaction_id=interaction_id, event_type=event_type
    )
