"""Index past conversations for Ask Kora's search (ASK-CI-31).

The one-minute sweep indexes the last two days; this backfills older ones,
newest first, with the same rules. Safe to stop and run again: it only takes
conversations that were never indexed or changed since. ``--again`` indexes
every conversation in the range again, after the chunk format changes.

    python manage.py index_conversations --days 90
    python manage.py index_conversations --days 90 --again
"""

from datetime import timedelta

from asgiref.sync import async_to_sync
from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.assistant.index.sweep import index_pending, mark_for_reindex

BATCH = 100


class Command(BaseCommand):
    help = "Index past conversations for Ask Kora search."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=90)
        parser.add_argument("--organisation", help="Only this organisation id.")
        parser.add_argument(
            "--limit", type=int, default=0, help="Stop after this many (0: all)."
        )

        parser.add_argument(
            "--again",
            action="store_true",
            help="Index conversations that are already indexed too.",
        )

    def handle(self, *args, **options):
        since = timezone.now() - timedelta(days=options["days"])
        limit = options["limit"]

        if options["again"]:
            marked = async_to_sync(mark_for_reindex)(
                since=since, organisation_id=options["organisation"]
            )
            self.stdout.write(f"{marked} conversations to index again")

        total = failed = 0
        while not limit or total < limit:
            batch = BATCH if not limit else min(BATCH, limit - total)
            result = async_to_sync(index_pending)(
                limit=batch, since=since, organisation_id=options["organisation"]
            )
            total += result["indexed"]
            failed += result["failed"]
            self.stdout.write(f"indexed {total}, failed {failed}")

            # A failed conversation stays pending; stop instead of looping on it.
            if result["indexed"] == 0:
                break

        self.stdout.write(
            self.style.SUCCESS(f"Done: {total} indexed, {failed} failed.")
        )
