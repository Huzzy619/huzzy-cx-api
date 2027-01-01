"""Fail when an Ask Kora tool is laxer than the page route it mirrors
(ASK-TOOL-21). With ``--markdown PATH``, also write the coverage report."""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.assistant.tools.coverage import (
    candidate_rows,
    coverage_rows,
    failures,
    markdown,
)


class Command(BaseCommand):
    help = "Check Ask Kora tool permissions against the routes they mirror."

    def add_arguments(self, parser):
        parser.add_argument("--markdown", help="Write the report to this file.")

    def handle(self, *args, **options):
        rows = coverage_rows()
        for row in rows:
            self.stdout.write(
                f"{row.status:<9} {row.tool:<30} {row.permission:<40} {row.route}"
            )

        if options.get("markdown"):
            Path(options["markdown"]).write_text(markdown(rows, candidate_rows()))
            self.stdout.write(f"Wrote {options['markdown']}")

        bad = failures(rows)
        if bad:
            names = ", ".join(row.tool for row in bad)
            raise CommandError(
                f"Tools whose permission doesn't match the route: {names}"
            )

        self.stdout.write(self.style.SUCCESS(f"{len(rows)} tools checked."))
