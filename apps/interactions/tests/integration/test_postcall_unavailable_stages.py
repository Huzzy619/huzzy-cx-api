"""Stages with nothing real to produce say so and write nothing."""

import importlib

import pytest

from apps.interactions.models import InteractionSummary, QualityEvaluation
from apps.interactions.services.postcall import extract_deep, grade_qa
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]


async def _run(stage, interaction):
    return await stage(
        interaction_id=interaction.id,
        organisation_id=interaction.organisation_id,
    )


async def test_quality_grading_writes_no_score(interaction):
    first = await _run(grade_qa, interaction)
    again = await _run(grade_qa, interaction)

    assert (
        first
        == again
        == {
            "status": "skipped",
            "reason": "automatic_grading_unavailable",
        }
    )
    assert await QualityEvaluation.objects.acount() == 0


async def test_deep_extraction_adds_no_empty_findings(interaction):
    await InteractionSummary.objects.acreate(
        organisation_id=interaction.organisation_id,
        interaction=interaction,
        version=1,
        structured_outcome={"topic": "refund"},
    )

    result = await _run(extract_deep, interaction)

    assert result == {"status": "skipped", "reason": "deep_extraction_unavailable"}
    summary = await InteractionSummary.objects.aget(interaction=interaction)
    assert summary.structured_outcome == {"topic": "refund"}


async def test_cleanup_removes_only_the_placeholder_rows(interaction):
    async def _row(key, score, status="draft"):
        return await QualityEvaluation.objects.acreate(
            organisation_id=interaction.organisation_id,
            interaction=interaction,
            rubric_key=key,
            total_score=score,
            status=status,
        )

    await _row("stub", 0)
    reviewed = await _row("service-v1", 0)
    scored_stub_name = await factories.InteractionFactory.create(
        organisation=await _organisation(interaction)
    )
    keep = await QualityEvaluation.objects.acreate(
        organisation_id=interaction.organisation_id,
        interaction=scored_stub_name,
        rubric_key="stub",
        total_score=75,
        status="draft",
    )

    from asgiref.sync import sync_to_async
    from django.apps import apps

    migration = importlib.import_module(
        f"apps.interactions.migrations.{_cleanup_migration()}"
    )
    await sync_to_async(migration.delete_placeholder_reviews)(apps, None)

    remaining = {
        row async for row in QualityEvaluation.objects.values_list("pk", flat=True)
    }
    assert remaining == {reviewed.pk, keep.pk}


def _cleanup_migration() -> str:
    from pathlib import Path

    folder = Path(__file__).resolve().parents[2] / "migrations"
    (match,) = folder.glob("*_remove_placeholder_quality_reviews.py")
    return match.stem


async def _organisation(interaction):
    from apps.organisations.models import Organisation

    return await Organisation.objects.aget(pk=interaction.organisation_id)
