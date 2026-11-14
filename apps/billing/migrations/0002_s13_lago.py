import uuid

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("billing", "0001_s15_credits"),
        ("organisations", "0002_s14_developer_api"),
    ]

    operations = [
        migrations.CreateModel(
            name="BillingCustomerLink",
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
                ("external_customer_id", models.CharField(max_length=120, unique=True)),
                ("lago_customer_id", models.CharField(blank=True, default="", max_length=64)),
                (
                    "external_subscription_id",
                    models.CharField(max_length=120, unique=True),
                ),
                (
                    "lago_subscription_id",
                    models.CharField(blank=True, default="", max_length=64),
                ),
                ("lago_wallet_id", models.CharField(blank=True, default="", max_length=64)),
                ("wallet_code", models.CharField(default="kora_prepaid", max_length=80)),
                ("plan_code", models.CharField(default="kora_default", max_length=80)),
                ("currency", models.CharField(default="NGN", max_length=8)),
                ("profile", models.JSONField(blank=True, default=dict)),
                (
                    "organisation",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="billing_customer_link",
                        to="organisations.organisation",
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="UsageEmissionAudit",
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
                ("idempotency_key", models.CharField(max_length=255)),
                ("metric_code", models.CharField(max_length=80)),
                ("properties", models.JSONField(blank=True, default=dict)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("pending", "Pending"),
                            ("accepted", "Accepted"),
                            ("rejected", "Rejected"),
                            ("skipped", "Skipped"),
                        ],
                        default="pending",
                        max_length=20,
                    ),
                ),
                ("lago_accepted_at", models.DateTimeField(blank=True, null=True)),
                ("last_error", models.TextField(blank=True, default="")),
                (
                    "organisation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="usage_emission_audits",
                        to="organisations.organisation",
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="PaymentMethodRef",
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
                    "gateway",
                    models.CharField(
                        choices=[("paystack", "Paystack"), ("stripe", "Stripe")],
                        max_length=20,
                    ),
                ),
                ("external_id", models.CharField(max_length=120)),
                ("is_default", models.BooleanField(default=False)),
                ("metadata", models.JSONField(blank=True, default=dict)),
                (
                    "organisation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="payment_method_refs",
                        to="organisations.organisation",
                    ),
                ),
            ],
        ),
        migrations.AddConstraint(
            model_name="usageemissionaudit",
            constraint=models.UniqueConstraint(
                fields=("organisation", "idempotency_key"),
                name="uniq_usage_emission_idempotency",
            ),
        ),
        migrations.AddIndex(
            model_name="usageemissionaudit",
            index=models.Index(
                fields=["organisation", "-created_at"],
                name="usage_emission_org_created_idx",
            ),
        ),
        migrations.AddConstraint(
            model_name="paymentmethodref",
            constraint=models.UniqueConstraint(
                fields=("organisation", "gateway", "external_id"),
                name="uniq_payment_method_ref",
            ),
        ),
    ]
