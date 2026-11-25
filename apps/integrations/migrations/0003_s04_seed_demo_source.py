"""Seed the Mockoon OpenAPI source for organisations that already exist."""

from django.db import migrations


def seed_existing_organisations(apps, schema_editor):
    from apps.integrations.services.seed import seed_demo_openapi_source
    from apps.organisations.models import Organisation

    # Select only the id, and bypass the soft-delete manager: its `archived_at IS NULL` filter
    # references a column that organisations.0004 adds later, so on a fresh database
    # (every testcontainers run) the plain `objects` manager fails here.
    for organisation in Organisation.super_objects.only("id"):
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
