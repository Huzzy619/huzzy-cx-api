from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("interactions", "0005_alter_postcallpipelinejob_created_at_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="interaction",
            name="is_simulation",
            field=models.BooleanField(default=False),
        ),
    ]
