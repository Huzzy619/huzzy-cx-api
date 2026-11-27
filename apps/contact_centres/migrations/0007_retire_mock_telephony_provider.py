"""The mock telephony provider is gone; rows that named it use LiveKit."""

from django.db import migrations


def _use_livekit(apps, schema_editor):
    connection_model = apps.get_model("contact_centres", "ChannelConnection")
    connection_model.objects.filter(provider="mock").update(provider="livekit")


class Migration(migrations.Migration):
    dependencies = [("contact_centres", "0006_channelconnection_archived_at_and_more")]

    operations = [migrations.RunPython(_use_livekit, migrations.RunPython.noop)]
