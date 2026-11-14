from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("actions", "0001_s11_high_risk"),
    ]

    operations = [
        migrations.AddField(
            model_name="actionrequest",
            name="workflow_run_id",
            field=models.UUIDField(blank=True, null=True),
        ),
    ]
