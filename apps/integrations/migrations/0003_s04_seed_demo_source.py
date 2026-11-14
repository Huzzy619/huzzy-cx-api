"""Seed the Mockoon OpenAPI source for organisations that already exist."""

from django.db import migrations


def seed_existing_organisations(apps, schema_editor):
    from apps.integrations.services.seed import seed_demo_openapi_source
    from apps.organisations.models import Organisation

    # Select only the id: this runs before later migrations add columns.
    for organisation in Organisation.objects.only("id"):
        seed_demo_openapi_source(organisation)


class Migration(migrations.Migration):
    dependencies = [
        ("integrations", "0002_s04_tool_proxy"),
        ("organisations", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(
            seed_existing_organisations, migrations.RunPython.noop
        ),
    ]
