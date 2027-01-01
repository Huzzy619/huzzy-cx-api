"""Prepare the home page demo. Each deployment runs this.

    manage.py set_up_public_demo

The first run adds four sample agents. Every run puts all agents live and
refreshes what they know about Kora. Change them in the admin, under
Home page agents.
"""

from pathlib import Path

from asgiref.sync import async_to_sync
from django.conf import settings
from django.core.management.base import BaseCommand

from apps.public_demo.services.setup import SetUpPublicDemoService


class Command(BaseCommand):
    help = "Prepare the home page demo and put its agents live."

    def add_arguments(self, parser):
        parser.add_argument(
            "--docs",
            type=Path,
            default=settings.BASE_DIR / "docs",
            help="The documentation folder the receptionist learns from.",
        )

    def handle(self, *args, **options):
        report = async_to_sync(SetUpPublicDemoService(docs=options["docs"]).process)()
        self.stdout.write(f"Live: {', '.join(report.live)}")

        for warning in report.warnings:
            self.stdout.write(self.style.WARNING(warning))
