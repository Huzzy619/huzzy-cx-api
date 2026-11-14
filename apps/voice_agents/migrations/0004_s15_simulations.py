import uuid

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("organisations", "0002_s14_developer_api"),
        ("voice_agents", "0003_s05_decision_trace"),
    ]

    operations = [
        migrations.CreateModel(
            name="VoiceAgentScenarioGroup",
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
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("name", models.CharField(max_length=120)),
                ("scenarios", models.JSONField(blank=True, default=list)),
                ("is_builtin", models.BooleanField(default=False)),
                (
                    "organisation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="voice_agent_scenario_groups",
                        to="organisations.organisation",
                    ),
                ),
                (
                    "voice_agent",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="scenario_groups",
                        to="voice_agents.voiceagent",
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="CloudSimulationRun",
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
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "mode",
                    models.CharField(
                        choices=[("text", "Text"), ("audio", "Audio")],
                        default="text",
                        max_length=20,
                    ),
                ),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("pending", "Pending"),
                            ("running", "Running"),
                            ("completed", "Completed"),
                            ("failed", "Failed"),
                            ("cancelled", "Cancelled"),
                        ],
                        default="pending",
                        max_length=20,
                    ),
                ),
                ("livekit_run_id", models.CharField(blank=True, default="", max_length=120)),
                ("credits_held", models.PositiveIntegerField(default=0)),
                ("credits_settled", models.BooleanField(default=False)),
                ("hold_ledger_id", models.UUIDField(blank=True, null=True)),
                ("summary", models.JSONField(blank=True, default=dict)),
                ("error", models.TextField(blank=True, default="")),
                ("created_by_id", models.UUIDField(blank=True, null=True)),
                ("idempotency_key", models.CharField(blank=True, default="", max_length=255)),
                (
                    "organisation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="cloud_simulation_runs",
                        to="organisations.organisation",
                    ),
                ),
                (
                    "scenario_group",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="runs",
                        to="voice_agents.voiceagentscenariogroup",
                    ),
                ),
                (
                    "voice_agent",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="cloud_simulation_runs",
                        to="voice_agents.voiceagent",
                    ),
                ),
                (
                    "voice_agent_version",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="cloud_simulation_runs",
                        to="voice_agents.voiceagentversion",
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="ChatTestThread",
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
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("thread_key", models.CharField(max_length=120)),
                ("messages", models.JSONField(blank=True, default=list)),
                (
                    "organisation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="chat_test_threads",
                        to="organisations.organisation",
                    ),
                ),
                (
                    "voice_agent",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="chat_test_threads",
                        to="voice_agents.voiceagent",
                    ),
                ),
                (
                    "voice_agent_version",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="chat_test_threads",
                        to="voice_agents.voiceagentversion",
                    ),
                ),
            ],
        ),
        migrations.AddIndex(
            model_name="voiceagentscenariogroup",
            index=models.Index(
                fields=["organisation", "voice_agent"],
                name="va_scenario_org_agent_idx",
            ),
        ),
        migrations.AddIndex(
            model_name="cloudsimulationrun",
            index=models.Index(
                fields=["organisation", "-created_at"],
                name="cloud_sim_org_created_idx",
            ),
        ),
        migrations.AddConstraint(
            model_name="chattestthread",
            constraint=models.UniqueConstraint(
                fields=("organisation", "voice_agent", "thread_key"),
                name="uniq_chat_test_thread",
            ),
        ),
    ]
