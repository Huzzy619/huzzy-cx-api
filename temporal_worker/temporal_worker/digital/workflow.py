"""DigitalAgentWorkflow — durable messaging agent on kora.workflows."""

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from temporal_worker.digital.activities import (
        escalate_to_queue,
        run_digital_turn,
        send_digital_message,
    )

_RETRY = RetryPolicy(maximum_attempts=3, initial_interval=timedelta(seconds=1))
_ONCE = RetryPolicy(maximum_attempts=1)
_TURN_TIMEOUT = timedelta(seconds=60)
_SEND_TIMEOUT = timedelta(seconds=30)
_IDLE = timedelta(hours=24)


@workflow.defn(name="DigitalAgentWorkflow")
class DigitalAgentWorkflow:
    def __init__(self) -> None:
        self.messages: list[dict] = []
        self._message_mark = 0
        self._decision = ""
        self._decision_seq = 0
        self._approval_token = 0
        self.stage = "started"
        self.turns = 0

    @workflow.run
    async def run(
        self,
        interaction_id: str,
        organisation_id: str,
        correlation_id: str,
        initial: dict | None = None,
    ) -> dict:
        if initial:
            self.messages.append(initial)
        base = {
            "interaction_id": interaction_id,
            "organisation_id": organisation_id,
            "correlation_id": correlation_id or "",
        }
        while True:
            self.stage = "waiting_message"
            try:
                await workflow.wait_condition(self._message_ready, timeout=_IDLE)
            except TimeoutError:
                self.stage = "idle_timeout"
                return {"status": "idle_timeout", "turns": self.turns}

            inbound = self.messages[self._message_mark]
            self._message_mark += 1
            outcome = await self._process_inbound(base, inbound)
            if outcome is not None:
                return outcome

    async def _process_inbound(self, base: dict, inbound: dict) -> dict | None:
        self.stage = "turn"
        self.turns += 1
        turn = await workflow.execute_activity(
            run_digital_turn,
            {
                **base,
                "body": inbound.get("body") or "",
                "customer_key": inbound.get("customer_key") or "",
                "message_id": inbound.get("message_id") or "",
            },
            start_to_close_timeout=_TURN_TIMEOUT,
            retry_policy=_RETRY,
        )

        if turn.get("escalate"):
            return await self._handle_escalation(base, inbound, turn)

        if turn.get("needs_approval"):
            await self._handle_approval_gate(base, inbound, turn)
            return None

        if turn.get("reply"):
            await self._send(
                base,
                body=str(turn["reply"]),
                message_id=str(inbound.get("message_id") or self.turns),
            )
        return None

    async def _handle_escalation(self, base: dict, inbound: dict, turn: dict) -> dict:
        self.stage = "escalate"
        outcome = await workflow.execute_activity(
            escalate_to_queue,
            {**base, "reason": "digital_agent_handoff"},
            start_to_close_timeout=_SEND_TIMEOUT,
            retry_policy=_RETRY,
        )
        if turn.get("reply"):
            await self._send(
                base,
                body=str(turn["reply"]),
                message_id=str(inbound.get("message_id") or self.turns),
            )
        self.stage = "handed_off"
        return {"status": "escalated", "outcome": outcome, "turns": self.turns}

    async def _handle_approval_gate(
        self, base: dict, inbound: dict, turn: dict
    ) -> None:
        self._approval_token += 1
        token = self._approval_token
        if turn.get("reply"):
            await self._send(
                base,
                body=str(turn["reply"]),
                message_id=f"{inbound.get('message_id') or self.turns}:hitl",
            )
        self.stage = "waiting_approval"
        try:
            await workflow.wait_condition(
                lambda expected=token: self._decision_seq == expected,
                timeout=timedelta(hours=24),
            )
        except TimeoutError:
            self.stage = "approval_timeout"
            return
        if self._decision != "approved":
            await self._send(
                base,
                body="That request was not approved. How else can I help?",
                message_id=f"{inbound.get('message_id') or self.turns}:rej",
            )
            return
        await self._send(
            base,
            body="Approved — I’ve noted that and will continue.",
            message_id=f"{inbound.get('message_id') or self.turns}:ok",
        )

    async def _send(self, base: dict, *, body: str, message_id: str) -> dict:
        self.stage = "send"
        return await workflow.execute_activity(
            send_digital_message,
            {
                **base,
                "body": body,
                "idempotency_key": f"digital-out:{message_id}",
            },
            start_to_close_timeout=_SEND_TIMEOUT,
            # Idempotent outbound: do not double-send on activity retry storms
            # beyond a single logical attempt when key is stable.
            retry_policy=_ONCE,
        )

    @workflow.signal(name="message.received")
    async def message_received(self, payload: dict | None = None) -> None:
        self.messages.append(payload or {})

    @workflow.signal(name="approval.granted")
    async def approval_granted(self, payload: dict | None = None) -> None:
        del payload
        self._decision = "approved"
        self._decision_seq = self._approval_token

    @workflow.signal(name="approval.rejected")
    async def approval_rejected(self, payload: dict | None = None) -> None:
        del payload
        self._decision = "rejected"
        self._decision_seq = self._approval_token

    @workflow.query(name="get_digital_status")
    def get_digital_status(self) -> dict:
        return {
            "stage": self.stage,
            "turns": self.turns,
            "pending_messages": max(0, len(self.messages) - self._message_mark),
        }

    def _message_ready(self) -> bool:
        return len(self.messages) > self._message_mark
