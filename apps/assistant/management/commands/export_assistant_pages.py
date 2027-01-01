"""Write the Ask Kora page registry as ``assistant-pages.json`` for the
clients (ASK-CTX-03). With ``--check``, fail when a copy is out of date.

By default it writes into the web and mobile repos next to this one.
"""

import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.assistant.context.pages import registry_json

CLIENT_COPIES = (
    "../huzzy-cx/src/features/assistant/assistant-pages.json",
    "../huzzy-cx-mobile/src/features/assistant/assistant-pages.json",
)


class Command(BaseCommand):
    help = "Write assistant-pages.json for the web and mobile apps."

    def add_arguments(self, parser):
        parser.add_argument("paths", nargs="*", help="Files to write.")
        parser.add_argument("--check", action="store_true")

    def handle(self, *args, **options):
        """Write the page list to each client, or with ``--check`` report stale copies.

        A client folder that is not on this machine is skipped, so the API can be
        worked on alone.
        """

        text = json.dumps(registry_json(), indent=2) + "\n"
        paths = options["paths"] or [
            Path(settings.BASE_DIR) / copy for copy in CLIENT_COPIES
        ]
        stale = []
        for path in map(Path, paths):
            if options["check"]:
                if not path.exists() or path.read_text() != text:
                    stale.append(str(path))
                continue

            if not path.parent.exists():
                self.stderr.write(f"Skipped {path}: no such folder.")
                continue

            path.write_text(text)
            self.stdout.write(f"Wrote {path}")

        if stale:
            raise CommandError(f"Out of date: {', '.join(stale)}")
