from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("integrations", "0005_knowledge_document_provenance"),
    ]

    operations = [
        migrations.AddField(
            model_name="tooldefinition",
            name="hra_code",
            field=models.CharField(
                blank=True,
                help_text="HighRiskActionDefinition.code when action_tier is high_risk.",
                max_length=80,
            ),
        ),
    ]
