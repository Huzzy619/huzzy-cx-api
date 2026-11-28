"""Live run overlay (RT frame `workflow_run.updated`, DAG-61)."""

import logging

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db.models.signals import post_save
from django.dispatch import receiver

from apps.workflows.models import WorkflowRun, WorkflowRunNode

logger = logging.getLogger(__name__)


def _publish(organisation_id, payload: dict) -> None:
    layer = get_channel_layer()
    if layer is None:
        return
    message = {
        "type": "workspace.frame",
        "frame": "workflow_run.updated",
        "payload": payload,
    }
    try:
        async_to_sync(layer.group_send)(f"org.{organisation_id}.workspace", message)
    except Exception:  # noqa: BLE001 - live updates are best effort
        logger.exception("Failed to publish workflow_run.updated")


@receiver(post_save, sender=WorkflowRun, dispatch_uid="workflows.run_updated")
def run_updated(sender, instance: WorkflowRun, **kwargs) -> None:
    _publish(
        instance.organisation_id,
        {
            "run_id": str(instance.pk),
            "definition_id": str(instance.definition_id),
            "status": instance.status,
        },
    )


@receiver(post_save, sender=WorkflowRunNode, dispatch_uid="workflows.run_node_updated")
def run_node_updated(sender, instance: WorkflowRunNode, **kwargs) -> None:
    run = (
        WorkflowRun.objects.filter(pk=instance.run_id)
        .values("organisation_id", "definition_id", "status")
        .first()
    )
    if run is None:
        return
    _publish(
        run["organisation_id"],
        {
            "run_id": str(instance.run_id),
            "definition_id": str(run["definition_id"]),
            "status": run["status"],
        },
    )
