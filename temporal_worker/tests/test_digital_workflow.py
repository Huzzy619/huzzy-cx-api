"""DigitalAgentWorkflow: gathering, order, repeats, people and closing."""

import asyncio
from collections.abc import Callable

import pytest
from temporalio import activity
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from temporal_worker.digital.workflow import DigitalAgentWorkflow

QUEUE = "test-digital"


class Api:
    """Stands in for the API routes the activities call."""

    def __init__(self, answers: list[dict] | None = None, offers=None):
        self.answers = answers or []
        self.offers = offers or []
        self.turns: list[str] = []
        self.closed: list[str] = []
        self.gave_up: list[str] = []
        self.fail = False
        self.closes: list[dict] = []

    def activities(self) -> list[Callable]:
        @activity.defn(name="run_text_turn")
        async def turn(payload: dict) -> dict:
            if self.fail:
                raise ApplicationError("down", non_retryable=True)

            self.turns.append(payload["turn_key"])
            return self.answers.pop(0) if self.answers else {"action": "replied"}

        @activity.defn(name="give_up_turn")
        async def give_up(payload: dict) -> dict:
            self.gave_up.append(payload["turn_key"])
            return {"action": "with_people"}

        @activity.defn(name="offer_to_people")
        async def offer(payload: dict) -> dict:
            return {"with_people": self.offers.pop(0) if self.offers else False}

        @activity.defn(name="close_conversation")
        async def close(payload: dict) -> dict:
            self.closed.append(payload["reason"])
            return self.closes.pop(0) if self.closes else {"closed": True}

        return [turn, give_up, offer, close]


async def _run(api: Api, script) -> dict:
    async with (
        await WorkflowEnvironment.start_time_skipping() as env,
        Worker(
            env.client,
            task_queue=QUEUE,
            workflows=[DigitalAgentWorkflow],
            activities=api.activities(),
        ),
    ):
        handle = await env.client.start_workflow(
            DigitalAgentWorkflow.run,
            args=["ix", "org", ""],
            id="digital:ix",
            task_queue=QUEUE,
            start_signal="message.received",
            start_signal_args=[{"message_id": "m1", "body": "hi"}],
        )

        await script(handle)
        return await handle.result()


async def _send(handle, *ids: str) -> None:
    for message_id in ids:
        await handle.signal("message.received", {"message_id": message_id})


async def _until(check: Callable[[], bool]) -> None:
    for _ in range(200):
        if check():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("it never happened")


def test_quick_messages_get_one_turn_and_repeats_are_ignored():
    api = Api()

    async def script(handle):
        await _send(handle, "m2", "m1", "m2")

    result = asyncio.run(_run(api, script))
    assert api.turns == ["m2"]
    assert result == {"status": "closed", "turns": 1}
    assert api.closed == ["idle"]


def test_a_later_message_gets_its_own_turn():
    api = Api()

    async def script(handle):
        await _until(lambda: len(api.turns) == 1)
        await _send(handle, "m2")
        await _until(lambda: len(api.turns) == 2)

    asyncio.run(_run(api, script))
    assert api.turns == ["m1", "m2"]


@pytest.mark.parametrize("action", ["with_people", "finished"])
def test_it_stops_when_the_agent_is_done(action):
    api = Api([{"action": action}])

    async def script(handle):
        return None

    result = asyncio.run(_run(api, script))
    assert result["status"] == action
    assert api.closed == []


def test_an_offered_conversation_waits_for_the_person():
    api = Api([{"action": "with_people", "waiting_for_person": True}], [False, True])

    async def script(handle):
        return None

    assert asyncio.run(_run(api, script))["status"] == "with_people"
    assert api.offers == []


def test_a_close_that_finds_a_new_message_keeps_going():
    api = Api()
    api.closes = [{"closed": False}, {"closed": True}]

    async def script(handle):
        return None

    assert asyncio.run(_run(api, script))["status"] == "closed"
    assert api.closed == ["idle", "idle"]


def test_goodbye_closes_with_its_own_reason():
    api = Api([{"action": "ended"}])

    async def script(handle):
        return None

    asyncio.run(_run(api, script))
    assert api.closed == ["agent_ended"]


def test_a_waiting_conversation_is_offered_until_someone_takes_it():
    api = Api([{"action": "replied", "waiting_for_person": True}], [False, True])

    async def script(handle):
        return None

    result = asyncio.run(_run(api, script))
    assert result["status"] == "with_people"
    assert api.offers == []
    assert api.closed == []


def test_a_turn_that_cannot_be_answered_goes_to_people():
    api = Api()
    api.fail = True

    async def script(handle):
        return None

    result = asyncio.run(_run(api, script))
    assert api.gave_up == ["m1"]
    assert result["status"] == "with_people"
