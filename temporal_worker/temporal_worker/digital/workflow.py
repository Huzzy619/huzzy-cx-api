"""DigitalAgentWorkflow: one customer conversation, one turn at a time.

The API decides and sends everything (``/internal/messaging/turn``). This
workflow only keeps time: it gathers quick messages into one turn, retries,
offers a waiting conversation to people again, and closes a quiet one.
"""

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from temporal_worker.digital.activities import (
        close_conversation,
        give_up_turn,
        offer_to_people,
        run_text_turn,
    )

# People often send one thought as several messages.
_GATHER = timedelta(seconds=3)
_GATHER_ROUNDS = 4
# A turn may use several tools. The API stops itself first (TEXT_AGENT_TURN_SECONDS).
_TURN_TIMEOUT = timedelta(seconds=130)
_TURN_RETRY = RetryPolicy(
    maximum_attempts=5,
    initial_interval=timedelta(seconds=5),
    backoff_coefficient=3,
)
_QUICK_TIMEOUT = timedelta(seconds=30)
_QUICK_RETRY = RetryPolicy(
    maximum_attempts=10,
    initial_interval=timedelta(seconds=2),
    maximum_interval=timedelta(minutes=1),
)
_IDLE = timedelta(hours=24)
_AFTER_GOODBYE = timedelta(minutes=10)
_OFFER_EVERY = timedelta(minutes=2)
_OFFER_EVERY_LATER = timedelta(minutes=10)
_QUICK_OFFERS = 30


@workflow.defn(name="DigitalAgentWorkflow")
class DigitalAgentWorkflow:
    def __init__(self) -> None:
        self.messages: list[dict] = []
        self._seen: set[str] = set()
        self._mark = 0
        self.stage = "started"
        self.turns = 0

    @workflow.run
    async def run(
        self, interaction_id: str, organisation_id: str, correlation_id: str
    ) -> dict:
        """Keep a written conversation with the AI agent going until it is over.

        Waits for a message, gathers any that arrive close together, then asks for one
        reply to all of them. After a quiet spell the conversation is closed, sooner if
        the agent already said goodbye. While a person is being found the agent stays
        with the customer.

        A message that arrives during the last turn is always answered.
        """

        base = {
            "interaction_id": interaction_id,
            "organisation_id": organisation_id,
            "correlation_id": correlation_id or "",
        }

        wait, reason, waiting_for_person = _IDLE, "idle", False

        while True:
            self.stage = "waiting_message"

            if waiting_for_person:
                if await self._wait_for_person(base):
                    return self._done("with_people")
            else:
                await self._next_message(wait)

            if not self._message_ready():
                closed = await self._quick(
                    close_conversation, {**base, "reason": reason}
                )
                if closed.get("with_people"):
                    return self._done("with_people")
                if closed.get("closed"):
                    return self._done("closed")

                continue  # a message arrived as it was closing

            await self._gather()
            turn = await self._turn(base)
            action = turn.get("action")
            waiting_for_person = bool(turn.get("waiting_for_person"))
            over = action == "finished" or (
                action == "with_people" and not waiting_for_person
            )
            if over and not self._message_ready():
                return self._done(str(action))

            ended = action == "ended"
            wait = _AFTER_GOODBYE if ended else _IDLE
            reason = "agent_ended" if ended else "idle"

    async def _turn(self, base: dict) -> dict:
        self.stage = "turn"
        self.turns += 1
        batch = self.messages[self._mark :]
        self._mark = len(self.messages)
        payload = {**base, "turn_key": str(batch[-1].get("message_id") or "")}

        try:
            return await workflow.execute_activity(
                run_text_turn,
                payload,
                start_to_close_timeout=_TURN_TIMEOUT,
                retry_policy=_TURN_RETRY,
            )
        except ActivityError:
            # The customer is never left without an answer.
            return await self._quick(give_up_turn, payload)

    async def _wait_for_person(self, base: dict) -> bool:
        """Offer the conversation again until someone takes it or a message comes."""

        started = workflow.now()
        offers = 0

        while workflow.now() - started < _IDLE:
            every = _OFFER_EVERY if offers < _QUICK_OFFERS else _OFFER_EVERY_LATER
            if await self._next_message(every):
                return False

            offers += 1
            offered = await self._quick(offer_to_people, base)
            if offered.get("with_people"):
                return True

        return False

    async def _gather(self) -> None:
        self.stage = "gathering"
        for _ in range(_GATHER_ROUNDS):
            count = len(self.messages)
            await workflow.sleep(_GATHER)

            if len(self.messages) == count:
                return

    async def _next_message(self, timeout: timedelta) -> bool:
        try:
            await workflow.wait_condition(self._message_ready, timeout=timeout)
        except TimeoutError:
            return False
        return True

    async def _quick(self, activity, payload: dict) -> dict:
        return await workflow.execute_activity(
            activity,
            payload,
            start_to_close_timeout=_QUICK_TIMEOUT,
            retry_policy=_QUICK_RETRY,
        )

    def _done(self, status: str) -> dict:
        self.stage = status
        return {"status": status, "turns": self.turns}

    @workflow.signal(name="message.received")
    async def message_received(self, payload: dict | None = None) -> None:
        message_id = str((payload or {}).get("message_id") or "")
        if not message_id or message_id in self._seen:
            return

        self._seen.add(message_id)
        self.messages.append(payload or {})

    @workflow.query(name="get_digital_status")
    def get_digital_status(self) -> dict:
        return {
            "stage": self.stage,
            "turns": self.turns,
            "pending_messages": max(0, len(self.messages) - self._mark),
        }

    def _message_ready(self) -> bool:
        return len(self.messages) > self._mark
