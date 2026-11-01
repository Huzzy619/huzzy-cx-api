"""Celery application for Kora CX."""

import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")

app = Celery(
    "kora_cx",
    include=[
        "workers.ai_tasks",
        "workers.campaign_tasks",
        "workers.interaction_tasks",
        "workers.outbox_tasks",
        "workers.retention_tasks",
    ],
)
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()


@app.task(bind=True, ignore_result=True)
def debug_task(self) -> None:  # pragma: no cover - operational helper
    print(f"Request: {self.request!r}")
