from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("integrations", "0004_knowledge_sources"),
    ]

    operations = [
        migrations.AddField(
            model_name="knowledgedocument",
            name="original_filename",
            field=models.CharField(blank=True, max_length=255),
        ),
        migrations.AddField(
            model_name="knowledgedocument",
            name="content_type",
            field=models.CharField(blank=True, max_length=128),
        ),
        migrations.AddField(
            model_name="knowledgedocument",
            name="size_bytes",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="knowledgedocument",
            name="object_key",
            field=models.CharField(blank=True, max_length=512),
        ),
        migrations.AddField(
            model_name="knowledgedocument",
            name="source_url",
            field=models.URLField(blank=True, max_length=2048),
        ),
    ]
