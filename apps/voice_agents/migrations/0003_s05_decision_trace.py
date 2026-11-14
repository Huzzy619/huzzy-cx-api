from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("voice_agents", "0002_s03_voice_ingress"),
    ]

    operations = [
        migrations.AddField(
            model_name="voicesession",
            name="decision_trace",
            field=models.JSONField(blank=True, default=list),
        ),
    ]
