"""Write the public API's OpenAPI document to ``openapi.json``.

The mobile app (``huzzy-cx-mobile``) generates its typed client from this
committed file, so it must change in the same commit as any schema change.
CI runs ``python manage.py export_openapi --check`` and fails when the file
is stale.
"""

import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from config.api import api

DEFAULT_OUTPUT = Path(settings.BASE_DIR) / "openapi.json"


def render_schema() -> str:
    schema = api.get_openapi_schema()
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


class Command(BaseCommand):
    help = "Export the OpenAPI schema to openapi.json (or verify it with --check)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--output",
            default=str(DEFAULT_OUTPUT),
            help="Path to write (default: openapi.json at the repo root).",
        )
        parser.add_argument(
            "--check",
            action="store_true",
            help="Exit non-zero if the file differs from the current schema.",
        )

    def handle(self, *args, **options):
        output = Path(options["output"])
        rendered = render_schema()

        if options["check"]:
            current = output.read_text(encoding="utf-8") if output.exists() else ""
            if current != rendered:
                raise CommandError(
                    f"{output.name} is stale. Run: python manage.py export_openapi"
                )

            self.stdout.write(f"{output.name} is up to date.")
            return

        output.write_text(rendered, encoding="utf-8")
        self.stdout.write(f"Wrote {output}")
