"""Write the published API reference to ``docs/openapi.json``.

It also sets the API address that the docs pages show. CI runs this with
``--check`` and fails when either file is out of date.
"""

import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.developer.public_api.openapi import build_public_openapi

DEFAULT_DOCS_DIR = Path(settings.BASE_DIR) / "docs"


def _render(data: dict) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


class Command(BaseCommand):
    help = "Export the public API spec used by the developer docs."

    def add_arguments(self, parser):
        parser.add_argument(
            "--docs-dir", default=str(DEFAULT_DOCS_DIR), help="Default: docs/."
        )
        parser.add_argument(
            "--check",
            action="store_true",
            help="Exit non-zero if a file is out of date, without writing.",
        )

    def handle(self, *args, **options):
        docs_dir = Path(options["docs_dir"])
        config_path = docs_dir / "docs.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        # Pages write {{api-url}}; Mintlify replaces it.
        config["variables"] = {"api-url": settings.DEVELOPER_DOCS_API_URL}
        files = {
            docs_dir / "openapi.json": _render(build_public_openapi()),
            config_path: _render(config),
        }

        if options["check"]:
            self._check(files)
            return

        for path, content in files.items():
            path.write_text(content, encoding="utf-8")
            self.stdout.write(f"Wrote {path}")

    def _check(self, files: dict[Path, str]) -> None:
        stale = [
            path.name
            for path, content in files.items()
            if not path.exists() or path.read_text(encoding="utf-8") != content
        ]
        if stale:
            raise CommandError(
                f"docs/{', docs/'.join(stale)} out of date. "
                "Run: python manage.py export_public_openapi"
            )

        self.stdout.write("The developer docs match the API.")
