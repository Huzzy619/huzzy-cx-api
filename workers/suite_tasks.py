"""Agent Studio test-suite runs (S31): one task per scenario."""

from asgiref.sync import async_to_sync

from apps.common.tasks import shared_task


@shared_task(
    name="workers.suite_tasks.run_suite_scenario",
    acks_late=True,
    reject_on_worker_lost=True,
)
def run_suite_scenario(result_id: str) -> str:
    from apps.voice_agents.services.testing.suites import execute_scenario

    async_to_sync(execute_scenario)(result_id)
    return result_id
