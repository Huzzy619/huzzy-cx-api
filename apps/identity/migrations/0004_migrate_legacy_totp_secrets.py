from django.db import migrations
from django.utils import timezone

from apps.identity.crypto import decrypt_secret, encrypt_secret


def forwards(apps, schema_editor):
    User = apps.get_model("identity", "User")
    MfaFactor = apps.get_model("identity", "MfaFactor")
    now = timezone.now()
    for user in User.objects.exclude(mfa_secret__isnull=True).exclude(mfa_secret=""):
        if user.mfa_enabled:
            MfaFactor.objects.create(
                user=user,
                kind="totp",
                is_default=True,
                confirmed_at=now,
                secret_encrypted=encrypt_secret(user.mfa_secret),
            )
        user.mfa_secret = None
        user.save(update_fields=["mfa_secret"])


def backwards(apps, schema_editor):
    User = apps.get_model("identity", "User")
    MfaFactor = apps.get_model("identity", "MfaFactor")
    for factor in MfaFactor.objects.filter(kind="totp", confirmed_at__isnull=False):
        User.objects.filter(pk=factor.user_id).update(
            mfa_secret=decrypt_secret(factor.secret_encrypted), mfa_enabled=True
        )


class Migration(migrations.Migration):
    dependencies = [
        ("identity", "0003_mfa_factors_and_otp"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
