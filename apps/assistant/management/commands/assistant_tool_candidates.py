"""List the API operations that could become Ask Kora tools (ASK-TOOL-20).

Reads ``openapi.json``, leaves out internal, webhook and auth routes, and
prints each operation's tier (read or write), the permission its route
checks, and the tool that covers it, if any. Nothing is registered: an
engineer picks from the list.
"""

from django.core.management.base import BaseCommand

from apps.assistant.tools.coverage import candidate_rows


class Command(BaseCommand):
    help = "List API operations that could become Ask Kora tools."

    def add_arguments(self, parser):
        parser.add_argument(
            "--reads", action="store_true", help="Only read operations."
        )
        parser.add_argument(
            "--uncovered", action="store_true", help="Only those no tool covers."
        )

    def handle(self, *args, **options):
        rows = candidate_rows()

        if options["reads"]:
            rows = [row for row in rows if row.tier == "read"]
        if options["uncovered"]:
            rows = [row for row in rows if not row.covered_by]

        for row in rows:
            self.stdout.write(
                f"{row.tier:<10} {row.method:<6} {row.path:<70} "
                f"{row.permission:<30} {row.covered_by}"
            )

        self.stdout.write(f"{len(rows)} operations.")
