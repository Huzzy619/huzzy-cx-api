import uuid

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("interactions", "0003_s04_tool_proxy"),
        ("organisations", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="interactionsummary",
            name="executive_summary",
            field=models.TextField(blank=True),
        ),
        migrations.AddField(
            model_name="interactionsummary",
            name="primary_intent",
            field=models.CharField(blank=True, max_length=80),
        ),
        migrations.AddField(
            model_name="interactionsummary",
            name="issue_category",
            field=models.CharField(blank=True, max_length=80),
        ),
        migrations.AddField(
            model_name="interactionsummary",
            name="disposition_draft",
            field=models.CharField(blank=True, max_length=80),
        ),
        migrations.AddField(
            model_name="interactionsummary",
            name="review_status",
            field=models.CharField(
                choices=[
                    ("draft", "Draft"),
                    ("accepted", "Accepted"),
                    ("edited", "Edited"),
                    ("rejected", "Rejected"),
                ],
                default="draft",
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="interactionsummary",
            name="temporal_executive_summary",
            field=models.TextField(blank=True),
        ),
        migrations.AddField(
            model_name="interactionsummary",
            name="temporal_disposition",
            field=models.CharField(blank=True, max_length=80),
        ),
        migrations.AddField(
            model_name="interactionsummary",
            name="temporal_summary_hash",
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name="interactionsummary",
            name="temporal_token_total",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.CreateModel(
            name="QualityEvaluation",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("rubric_key", models.CharField(default="stub", max_length=64)),
                ("total_score", models.FloatField(default=0)),
                ("score_breakdown", models.JSONField(blank=True, default=dict)),
                (
                    "status",
                    models.CharField(
                        choices=[("draft", "Draft")],
                        default="draft",
                        max_length=20,
                    ),
                ),
                (
                    "interaction",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="quality_evaluations",
                        to="interactions.interaction",
                    ),
                ),
                (
                    "organisation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="quality_evaluations",
                        to="organisations.organisation",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("interaction", "rubric_key"),
                        name="uniq_qa_inter_rubric",
                    )
                ],
            },
        ),
        migrations.CreateModel(
            name="PostCallPipelineJob",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "source",
                    models.CharField(
                        choices=[("celery", "Celery"), ("temporal", "Temporal")],
                        max_length=20,
                    ),
                ),
                (
                    "stage",
                    models.CharField(
                        choices=[
                            ("redacted", "Redacted"),
                            ("core", "Core"),
                            ("deep", "Deep"),
                            ("qa", "QA"),
                            ("final", "Final"),
                        ],
                        max_length=20,
                    ),
                ),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("pending", "Pending"),
                            ("completed", "Completed"),
                            ("failed", "Failed"),
                        ],
                        default="pending",
                        max_length=20,
                    ),
                ),
                ("input_tokens", models.PositiveIntegerField(default=0)),
                ("output_tokens", models.PositiveIntegerField(default=0)),
                ("estimated_cost_usd", models.FloatField(default=0)),
                ("result", models.JSONField(blank=True, default=dict)),
                (
                    "interaction",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="postcall_jobs",
                        to="interactions.interaction",
                    ),
                ),
                (
                    "organisation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="postcall_jobs",
                        to="organisations.organisation",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("interaction", "source", "stage"),
                        name="uniq_postcall_stage",
                    )
                ],
            },
        ),
    ]
