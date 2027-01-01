"""Welcome answers, checklist dismissal and the activation funnel (ACT-01, FLEET-42)."""

import logging

from django.utils import timezone

from apps.activation.models import OnboardingProfile
from apps.activation.sample import SAMPLE_Q
from apps.activation.services.templates import recommended_for

logger = logging.getLogger(__name__)


async def get_profile(organisation_id) -> OnboardingProfile:
    profile, _ = await OnboardingProfile.objects.aget_or_create(
        organisation_id=organisation_id
    )
    return profile


async def profile_payload(profile: OnboardingProfile) -> dict:
    from apps.interactions.models import Interaction

    org_rows = Interaction.objects.filter(organisation_id=profile.organisation_id)
    sample_count = await org_rows.filter(SAMPLE_Q).acount()
    has_real = await org_rows.filter(is_simulation=False).exclude(SAMPLE_Q).aexists()

    return {
        "goal": profile.goal,
        "industry": profile.industry,
        "welcomed": profile.welcomed_at is not None,
        "welcome_skipped": profile.welcome_skipped,
        "recommended_template": await recommended_for(profile.industry),
        "checklist_dismissed": profile.checklist_dismissed_at is not None,
        "sample_mode": profile.sample_mode,
        "sample_count": sample_count,
        "sample_auto_off": profile.sample_auto_off_at is not None,
        "has_real_conversations": has_real,
        "first_test_at": profile.first_test_at,
        "first_real_conversation_at": profile.first_real_conversation_at,
    }


async def update_profile(
    organisation_id,
    *,
    goal: str | None = None,
    industry: str | None = None,
    skipped: bool = False,
    dismiss_checklist: bool | None = None,
) -> OnboardingProfile:
    """Save the welcome answers, or that the person skipped them.

    Answering or skipping both count as welcomed, and ``welcomed_at`` keeps the
    first time only. Skipping counts as skipped only when no answer came with it.
    """

    profile = await get_profile(organisation_id)
    fields: list[str] = []

    if goal is not None:
        profile.goal = goal
        fields.append("goal")

    if industry is not None:
        profile.industry = industry
        fields.append("industry")

    if goal is not None or industry is not None or skipped:
        if profile.welcomed_at is None:
            profile.welcomed_at = timezone.now()
            fields.append("welcomed_at")

        profile.welcome_skipped = skipped and goal is None and industry is None
        fields.append("welcome_skipped")

    if dismiss_checklist is not None:
        profile.checklist_dismissed_at = timezone.now() if dismiss_checklist else None
        fields.append("checklist_dismissed_at")

    if fields:
        await profile.asave(update_fields=[*set(fields), "updated_at"])

    return profile


async def mark_first_test(organisation_id) -> None:
    """Sign-up to first test call or chat (the activation funnel's first step)."""

    try:
        from apps.organisations.models import Organisation

        profile = await get_profile(organisation_id)
        if profile.first_test_at is not None:
            return

        now = timezone.now()
        profile.first_test_at = now
        await profile.asave(update_fields=["first_test_at", "updated_at"])
        org = await Organisation.objects.only("created_at").aget(pk=organisation_id)
        logger.info(
            "activation.funnel first_test org=%s seconds_since_signup=%s",
            organisation_id,
            int((now - org.created_at).total_seconds()),
        )
    except Exception:  # noqa: BLE001 - bookkeeping never blocks a test
        logger.exception("activation first_test mark failed org=%s", organisation_id)
