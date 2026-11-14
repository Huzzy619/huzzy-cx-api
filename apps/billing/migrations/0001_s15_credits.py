import uuid

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ("organisations", "0002_s14_developer_api"),
    ]

    operations = [
        migrations.CreateModel(
            name="OrgCreditWallet",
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
                ("balance", models.PositiveIntegerField(default=0)),
                (
                    "organisation",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="credit_wallet",
                        to="organisations.organisation",
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="CreditLedgerEntry",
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
                ("delta", models.IntegerField()),
                ("balance_after", models.PositiveIntegerField()),
                (
                    "reason",
                    models.CharField(
                        choices=[
                            ("cloud_sim_hold", "Cloud sim hold"),
                            ("cloud_sim_settle", "Cloud sim settle"),
                            ("cloud_sim_release", "Cloud sim release"),
                            ("top_up", "Top up"),
                            ("grant", "Grant"),
                        ],
                        max_length=40,
                    ),
                ),
                ("idempotency_key", models.CharField(max_length=255)),
                ("ref_type", models.CharField(blank=True, default="", max_length=80)),
                ("ref_id", models.CharField(blank=True, default="", max_length=120)),
                ("metadata", models.JSONField(blank=True, default=dict)),
                (
                    "organisation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="credit_ledger_entries",
                        to="organisations.organisation",
                    ),
                ),
            ],
        ),
        migrations.AddConstraint(
            model_name="creditledgerentry",
            constraint=models.UniqueConstraint(
                fields=("organisation", "idempotency_key"),
                name="uniq_credit_ledger_idempotency",
            ),
        ),
        migrations.AddIndex(
            model_name="creditledgerentry",
            index=models.Index(
                fields=["organisation", "-created_at"],
                name="credit_ledger_org_created_idx",
            ),
        ),
    ]
