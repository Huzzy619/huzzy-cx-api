"""Quality review reads and actions (S29, INS-40).

Reviewers (``summaries:review``) see every evaluation, add notes and retry a
failed grade. Anyone else sees only evaluations of conversations they handled,
and the handling agent acknowledges or disputes a final grade.
"""

from typing import Any
from uuid import UUID

from django.db.models import Q
from django.http import Http404
from django.utils import timezone
from ninja.errors import HttpError

from apps.common.db import atomic_core
from apps.common.pagination import PagedRows
from apps.common.permissions import Permission
from apps.integrations.services.telemetry import capture_event
from apps.interactions.models import InteractionAssignment, QualityEvaluation
from apps.workforce.repositories import agent_profile_repository

_HANDLED = (InteractionAssignment.Status.ACCEPTED, InteractionAssignment.Status.ENDED)


def _is_reviewer(principal) -> bool:
    return principal.has_permission(Permission.SUMMARIES_REVIEW)


async def _profile(principal):
    if not principal.user_id:
        return None
    return await agent_profile_repository.afor_principal(
        organisation_id=principal.organisation_id, user_id=principal.user_id
    )


def _handled_by(profile) -> Q:
    return Q(interaction__assigned_agent=profile) | Q(
        interaction__assignments__agent=profile,
        interaction__assignments__status__in=_HANDLED,
    )


async def _handled(row: QualityEvaluation, profile) -> bool:
    if profile is None:
        return False
    return (
        await QualityEvaluation.objects.filter(pk=row.pk)
        .filter(_handled_by(profile))
        .aexists()
    )


def _serialize(row: QualityEvaluation, *, can_acknowledge: bool) -> dict[str, Any]:
    """One evaluation as the quality pages show it."""

    interaction = row.interaction
    return {
        "id": str(row.id),
        "interaction_id": str(row.interaction_id),
        "rubric_key": row.rubric_key,
        "total_score": row.total_score,
        "score_breakdown": row.score_breakdown or {},
        "status": row.status,
        "created_at": row.created_at,
        "graded_at": row.graded_at,
        "channel": interaction.channel,
        "customer_name": (
            interaction.customer.display_name if interaction.customer else ""
        ),
        "interaction_started_at": interaction.started_at,
        "evidence": row.evidence or [],
        "failure_reason": row.failure_reason or "",
        "model_name": row.model_name or "",
        "reviewer_notes": row.reviewer_notes or [],
        "agent_ack": row.agent_ack or QualityEvaluation.AgentAck.NONE,
        "dispute_note": row.dispute_note or "",
        "acked_at": row.acked_at,
        "can_acknowledge": can_acknowledge,
    }


def _base():
    return QualityEvaluation.objects.select_related(
        "interaction", "interaction__customer"
    )


async def list_evaluations(
    *, principal, status: str | None = None, interaction_id: UUID | None = None
) -> PagedRows:
    qs = _base().filter(organisation_id=principal.organisation_id)

    if status:
        qs = qs.filter(status=status)
    if interaction_id:
        qs = qs.filter(interaction_id=interaction_id)

    profile = await _profile(principal)

    if not _is_reviewer(principal):
        if profile is None:
            return PagedRows(qs.none())

        # A subquery, not a join: a review shows once however often its
        # conversation was handed over, and the count stays cheap.
        mine = QualityEvaluation.objects.filter(_handled_by(profile)).values("pk")
        qs = qs.filter(pk__in=mine)

    return PagedRows(
        qs.order_by("-created_at"), build=lambda rows: _page(rows, profile)
    )


async def _page(rows: list[QualityEvaluation], profile) -> list[dict]:
    own = set()

    if profile is not None and rows:
        own = {
            pk
            async for pk in QualityEvaluation.objects.filter(
                pk__in=[row.pk for row in rows]
            )
            .filter(_handled_by(profile))
            .values_list("pk", flat=True)
        }

    return [
        _serialize(
            row,
            can_acknowledge=row.pk in own
            and row.status == QualityEvaluation.Status.FINAL
            and row.agent_ack == QualityEvaluation.AgentAck.NONE,
        )
        for row in rows
    ]


async def _visible(*, principal, evaluation_id: UUID):
    row = (
        await _base()
        .filter(organisation_id=principal.organisation_id, pk=evaluation_id)
        .afirst()
    )
    if row is None:
        raise Http404

    profile = await _profile(principal)
    handled = await _handled(row, profile)
    if not _is_reviewer(principal) and not handled:
        raise Http404

    return row, handled


async def get_evaluation(*, principal, evaluation_id: UUID) -> dict:
    row, handled = await _visible(principal=principal, evaluation_id=evaluation_id)
    return _serialize(row, can_acknowledge=_can_ack(row, handled))


def _can_ack(row: QualityEvaluation, handled: bool) -> bool:
    return (
        handled
        and row.status == QualityEvaluation.Status.FINAL
        and row.agent_ack == QualityEvaluation.AgentAck.NONE
    )


async def _author_name(principal) -> str:
    from apps.identity.models import User

    user = await User.objects.filter(pk=principal.user_id).afirst()
    return (user.full_name or user.email) if user else ""


@atomic_core
def _append_note(evaluation_id, note: dict) -> None:
    row = QualityEvaluation.objects.select_for_update().get(pk=evaluation_id)
    row.reviewer_notes = [*(row.reviewer_notes or []), note]
    row.save(update_fields=["reviewer_notes", "updated_at"])


async def add_note(*, principal, evaluation_id: UUID, body: str) -> dict:
    if not _is_reviewer(principal):
        raise HttpError(403, "Only reviewers can add notes.")

    row, _handled_flag = await _visible(
        principal=principal, evaluation_id=evaluation_id
    )
    text = body.strip()
    if not text:
        raise HttpError(422, "Write a note first.")

    await _append_note(
        row.pk,
        {
            "author_user_id": str(principal.user_id),
            "author_name": await _author_name(principal),
            "body": text,
            "created_at": timezone.now().isoformat(),
        },
    )

    return await get_evaluation(principal=principal, evaluation_id=evaluation_id)


@atomic_core
def _store_ack(evaluation_id, decision: str, note: str, user_id) -> bool:
    row = QualityEvaluation.objects.select_for_update().get(pk=evaluation_id)
    if row.agent_ack != QualityEvaluation.AgentAck.NONE:
        return False

    row.agent_ack = decision
    row.dispute_note = note
    row.acked_at = timezone.now()
    row.acked_by_user_id = user_id
    row.save(
        update_fields=[
            "agent_ack",
            "dispute_note",
            "acked_at",
            "acked_by_user_id",
            "updated_at",
        ]
    )

    return True


async def acknowledge(
    *, principal, evaluation_id: UUID, decision: str, note: str = ""
) -> dict:
    row, handled = await _visible(principal=principal, evaluation_id=evaluation_id)
    if not handled:
        raise HttpError(
            403, "Only the agent who handled this conversation can respond."
        )

    if row.status != QualityEvaluation.Status.FINAL:
        raise HttpError(409, "This conversation has not been scored yet.")

    text = note.strip()
    if decision == QualityEvaluation.AgentAck.DISPUTED and not text:
        raise HttpError(422, "Say what you disagree with.")
    if not await _store_ack(row.pk, decision, text, principal.user_id):
        raise HttpError(409, "You have already responded to this review.")

    await capture_event(
        "quality_acknowledged",
        {
            "organisation_id": str(principal.organisation_id),
            "evaluation_id": str(row.pk),
            "decision": decision,
        },
    )

    return await get_evaluation(principal=principal, evaluation_id=evaluation_id)


async def retry(*, principal, evaluation_id: UUID) -> dict:
    if not _is_reviewer(principal):
        raise HttpError(403, "Only reviewers can retry grading.")

    row, _handled_flag = await _visible(
        principal=principal, evaluation_id=evaluation_id
    )
    if row.status != QualityEvaluation.Status.FAILED:
        raise HttpError(409, "Only a failed grade can be retried.")

    from workers.ai_tasks import grade_interaction_quality

    grade_interaction_quality.delay(str(row.interaction_id))

    return {"queued": True}
