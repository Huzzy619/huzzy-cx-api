import uuid

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ("contact_centres", "0002_s06_queue_overflow"),
        ("interactions", "0003_s04_tool_proxy"),
        ("organisations", "0001_initial"),
        ("workforce", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="RoutingAttempt",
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
                    "outcome",
                    models.CharField(
                        choices=[
                            ("reserved", "Reserved"),
                            ("rejected", "Rejected"),
                            ("timed_out", "Timed out"),
                            ("overflowed", "Overflowed"),
                            ("connected", "Connected"),
                        ],
                        max_length=20,
                    ),
                ),
                ("candidate_ranking", models.JSONField(blank=True, default=list)),
                ("evaluation_latency_ms", models.FloatField(default=0)),
                ("correlation_id", models.UUIDField(blank=True, null=True)),
                (
                    "interaction",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="routing_attempts",
                        to="interactions.interaction",
                    ),
                ),
                (
                    "organisation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="routing_attempts",
                        to="organisations.organisation",
                    ),
                ),
                (
                    "queue",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="routing_attempts",
                        to="contact_centres.queue",
                    ),
                ),
                (
                    "selected_agent",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="routing_attempts",
                        to="workforce.agentprofile",
                    ),
                ),
            ],
            options={
                "indexes": [
                    models.Index(
                        fields=["interaction", "created_at"],
                        name="routing_att_inter_idx",
                    )
                ],
            },
        ),
    ]
