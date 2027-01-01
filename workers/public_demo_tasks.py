"""Housekeeping for the home page demo."""

from asgiref.sync import async_to_sync

from apps.common.tasks import shared_task


@shared_task(name="workers.public_demo_tasks.close_finished_demo_calls")
def close_finished_demo_calls() -> int:
    from apps.public_demo.services.housekeeping import CloseFinishedDemoCallsService

    return async_to_sync(CloseFinishedDemoCallsService().process)()


@shared_task(name="workers.public_demo_tasks.delete_old_demo_texts")
def delete_old_demo_texts() -> int:
    from apps.public_demo.services.housekeeping import DeleteOldDemoTextsService

    return async_to_sync(DeleteOldDemoTextsService().process)()


@shared_task(name="workers.public_demo_tasks.publish_demo_agent")
def publish_demo_agent(demo_agent_id: str) -> None:
    from apps.public_demo.models import DemoAgent
    from apps.public_demo.services.publishing import PublishDemoAgentService

    agent = DemoAgent.objects.filter(pk=demo_agent_id).first()
    if agent is None:
        return

    try:
        async_to_sync(PublishDemoAgentService(agent).process)()
    except Exception:
        DemoAgent.objects.filter(pk=agent.pk).update(
            problem="The last change could not go live. Save it again to retry."
        )
        raise
