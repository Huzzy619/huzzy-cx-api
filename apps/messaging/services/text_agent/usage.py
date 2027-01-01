"""What AI messaging costs: the plan's monthly credits first, then the balance."""

from dataclasses import dataclass

from django.conf import settings

from apps.billing.models import CreditLedgerEntry, OrgCreditWallet
from apps.billing.plan_catalog import included_ai_messaging_credits
from apps.billing.services import events as billing_events
from apps.billing.services.lago.usage import record_usage
from apps.billing.services.plans.entitlements import plan_code_for_organisation
from apps.billing.services.wallet.credits import spend_up_to
from apps.common.db import atomic_core
from apps.messaging.models import TextAgentTurn
from apps.organisations.models import Organisation
from apps.voice_agents.models import WorkspaceUsageCounter
from apps.voice_agents.services.testing.suites import current_month

METRIC_CODE = "text_agent_tokens"
# Tell owners and admins as each share of the monthly credits is used.
NOTICE_AT = (80, 100)


@dataclass(frozen=True)
class Allowance:
    used: int
    included: int
    balance: int

    @property
    def can_answer(self) -> bool:
        return self.used < self.included or self.balance > 0


async def allowance_for(organisation_id) -> Allowance:
    plan_code = await plan_code_for_organisation(organisation_id=organisation_id)

    used = (
        await WorkspaceUsageCounter.objects.filter(
            organisation_id=organisation_id, month=current_month()
        )
        .values_list("text_agent_credits", flat=True)
        .afirst()
    )

    balance = (
        await OrgCreditWallet.objects.filter(organisation_id=organisation_id)
        .values_list("balance", flat=True)
        .afirst()
    )

    return Allowance(
        used=used or 0,
        included=included_ai_messaging_credits(plan_code),
        balance=balance or 0,
    )


def credits_for(*, tokens: int, audio_seconds: float = 0) -> int:
    """Rounded up. Audio costs what dictation to Ask Kora costs."""

    from apps.assistant.services.runs.metering import voice_credits_for

    rate = settings.TEXT_AGENT_CREDITS_PER_1K_TOKENS
    credits = -(-tokens * rate // 1000) if tokens > 0 else 0

    if audio_seconds > 0:
        credits += voice_credits_for(int(audio_seconds) or 1, dictation=True)

    return int(credits)


@atomic_core
def finish_turn(*, turn: TextAgentTurn, included: int) -> None:
    """Save the answer and charge for it, together and once."""

    stored = TextAgentTurn.objects.select_for_update().get(pk=turn.pk)
    if stored.status == TextAgentTurn.Status.ANSWERED:
        return

    turn.status = TextAgentTurn.Status.ANSWERED
    turn.claimed_at = None
    if turn.credits:
        _charge(turn, included=included)

    turn.save()


def _charge(turn: TextAgentTurn, *, included: int) -> None:
    organisation = Organisation.objects.get(pk=turn.organisation_id)
    WorkspaceUsageCounter.objects.get_or_create(
        organisation=organisation, month=current_month()
    )
    counter = WorkspaceUsageCounter.objects.select_for_update().get(
        organisation=organisation, month=current_month()
    )
    before = counter.text_agent_credits
    counter.text_agent_credits = before + turn.credits
    counter.save(update_fields=["text_agent_credits", "updated_at"])

    beyond = turn.credits - min(turn.credits, max(0, included - before))
    if beyond:
        turn.credits_charged = spend_up_to.sync(
            organisation=organisation,
            amount=beyond,
            idempotency_key=f"text-turn:{turn.pk}",
            ref_type="text_agent_turn",
            ref_id=str(turn.pk),
            reason=CreditLedgerEntry.Reason.AI_MESSAGING,
        )

    record_usage.sync(
        organisation=organisation,
        metric_code=METRIC_CODE,
        properties={
            "source": "text_agent",
            "interaction_id": str(turn.interaction_id),
            "input_tokens": turn.input_tokens,
            "output_tokens": turn.output_tokens,
            "credits": turn.credits,
            "credits_charged": turn.credits_charged,
        },
        idempotency_key=f"{METRIC_CODE}_{turn.pk}",
        aggregate_id=turn.pk,
        ref=str(turn.pk),
    )

    for percent in NOTICE_AT:
        mark = included * percent / 100
        if included and before < mark <= counter.text_agent_credits:
            billing_events.ai_messaging_allowance.sync(
                organisation=organisation,
                counter_id=counter.pk,
                percent=percent,
                used=counter.text_agent_credits,
                included=included,
            )
