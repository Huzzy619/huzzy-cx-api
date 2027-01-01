"""Celery application for Kora CX."""

import os

from celery import Celery
from celery.signals import worker_process_init

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")

app = Celery(
    "kora_cx",
    include=[
        "workers.ai_tasks",
        "workers.assistant_tasks",
        "workers.billing_tasks",
        "workers.cache_tasks",
        "workers.campaign_tasks",
        "workers.interaction_tasks",
        "workers.knowledge_tasks",
        "workers.notification_tasks",
        "workers.outbox_tasks",
        "workers.public_demo_tasks",
        "workers.reminder_tasks",
        "workers.retention_tasks",
        "workers.voice_tasks",
        "workers.suite_tasks",
        "workers.ticket_tasks",
        "workers.connection_tasks",
    ],
)
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()


@worker_process_init.connect
def _configure_logfire_in_worker(**_kwargs) -> None:
    """Re-configure Logfire inside each prefork worker process."""

    from config.observability import configure_observability

    configure_observability(role="celery", force=True)


@app.task(bind=True, ignore_result=True)
def debug_task(self) -> None:  # pragma: no cover - operational helper
    print(f"Request: {self.request!r}")
