"""Drop cached read models.

``manage.py cache_purge --org <id>``, ``--domain <name>`` or ``--all``.

Safe at any time: the next read rebuilds from the database. Only cache-layer
keys are touched, never locks, presence or throttles.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.common.cache_layer import keys
from apps.common.cache_layer.invalidation import purge_organisation, purge_pattern


class Command(BaseCommand):
    help = "Drop cached read models for an organisation, a domain, or everything."

    def add_arguments(self, parser) -> None:
        group = parser.add_mutually_exclusive_group(required=True)
        group.add_argument("--org", help="An organisation id.")
        group.add_argument("--domain", help="A cache domain, e.g. members or plans.")
        group.add_argument("--all", action="store_true", help="Every cached value.")

    def handle(self, *args, **options) -> None:
        if options["org"]:
            removed = purge_organisation(options["org"])
        elif options["domain"]:
            removed = purge_pattern(keys.domain_pattern(options["domain"]))
        elif options["all"]:
            removed = purge_pattern(keys.everything_pattern())
        else:  # pragma: no cover - argparse requires one
            raise CommandError("Choose --org, --domain or --all.")

        self.stdout.write(f"Removed {removed} cached entries.")
