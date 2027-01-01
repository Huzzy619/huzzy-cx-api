"""Kora working a screen (AK21, ASK-ACT-20 to 25).

The app decides, from each control's declared tier, whether Kora may press it,
asks first, or only shows where it is. The server does two things around that:

- reads a spoken or typed reply to "Save these changes?" with the same
  fail-closed classifier as plan approval (ASK-ACT-22), and
- writes every save, undo, decline and handover to the audit log "via Ask
  Kora", with the tier (ASK-ACT-23).

The screen's own request still goes through its own route, which authorises it
as it would a person's click.
"""

import logging
from typing import Any

from apps.assistant.plans import spoken
from apps.audit.models import AuditEvent, arecord_audit_event
from apps.common.base_service import BaseService
from apps.common.security import SecurityContext
from apps.organisations.models import Organisation

logger = logging.getLogger(__name__)

AUDIT_ACTION = "assistant.screen_action"


class ScreenDecisionService(BaseService):
    """approve, reject or other, for a save the app is waiting on."""

    def __init__(
        self,
        *,
        utterance: str,
        summary: str = "",
        frame_attached: bool = False,
        judge: spoken.Judge | None = None,
    ):
        self.utterance = utterance
        self.summary = summary
        self.frame_attached = frame_attached
        self.judge = judge

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        decision = await spoken.classify(
            self.utterance, self.summary or "these changes", self.judge
        )
        if decision == "approve" and self.frame_attached:
            # What is on a shared screen can say anything, and so can a voice
            # in the room: while sharing, a yes is a tap (ASK-VOICE-44).
            return {
                "decision": decision,
                "allowed": False,
                "reason": spoken.SHARING_REASON,
            }

        return {"decision": decision, "allowed": decision == "approve", "reason": ""}


class RecordScreenActionService(BaseService):
    def __init__(
        self,
        *,
        principal: SecurityContext,
        kind: str,
        target: str,
        tier: str,
        outcome: str,
        page: str = "",
    ):
        self.principal = principal
        self.kind = kind
        self.target = target
        self.tier = tier
        self.outcome = outcome
        self.page = page

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        await arecord_audit_event(
            organisation=Organisation(pk=self.principal.organisation_id),
            actor_type=AuditEvent.ActorType.USER,
            actor_id=str(self.principal.user_id),
            action=AUDIT_ACTION,
            resource_type="screen_action",
            resource_id=self.target,
            metadata={
                "via": "ask_kora",
                "kind": self.kind,
                "tier": self.tier,
                "outcome": self.outcome,
                "page": self.page,
            },
        )

        # One line per action, for the count by tier and outcome (ASK-ACT
        # observability): a high undo or decline rate means a tier is wrong.
        logger.info(
            "screen_action",
            extra={"tier": self.tier, "outcome": self.outcome, "kind": self.kind},
        )
        return {"recorded": True}
