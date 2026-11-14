import uuid

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("contact_centres", "0001_initial"),
        ("workforce", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="queue",
            name="business_hours",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="queue",
            name="overflow_action",
            field=models.CharField(
                choices=[
                    ("callback", "Callback"),
                    ("ticket", "Ticket"),
                    ("terminate", "Terminate"),
                ],
                default="terminate",
                max_length=20,
            ),
        ),
        migrations.CreateModel(
            name="QueueRequirement",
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
                ("min_proficiency", models.PositiveSmallIntegerField(default=1)),
                (
                    "queue",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="requirements",
                        to="contact_centres.queue",
                    ),
                ),
                (
                    "skill",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="queue_requirements",
                        to="workforce.agentskill",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("queue", "skill"),
                        name="uniq_queue_skill_req",
                    )
                ],
            },
        ),
    ]
