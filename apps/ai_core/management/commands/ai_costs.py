"""What our AI jobs cost us, by job and model."""

from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.ai_core.repositories.usage import ai_usage_repository

ROW = "{:<24} {:<26} {:>7} {:>12} {:>7} {:>10} {:>11}"


class Command(BaseCommand):
    help = "Show the tokens and cost of every AI job over the last days."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=30)

    def handle(self, *args, days: int, **options):
        """Print AI use and cost per job and model.

        Runs whose model has no known price are listed apart from the total, so a
        missing price never looks like a free model.
        """

        rows = list(
            ai_usage_repository.totals(since=timezone.now() - timedelta(days=days))
        )
        if not rows:
            self.stdout.write(f"No AI use recorded in the last {days} days.")
            return

        self.stdout.write(
            ROW.format("Job", "Model", "Runs", "Input", "Cached", "Output", "Cost USD")
        )

        for row in rows:
            share = 100 * row["cached"] / row["input"] if row["input"] else 0
            cost = "no price" if row["cost"] is None else f"{row['cost']:.4f}"
            self.stdout.write(
                ROW.format(
                    row["job"],
                    row["model"],
                    row["runs"],
                    row["input"],
                    f"{share:.0f}%",
                    row["output"],
                    cost,
                )
            )

        total = sum(row["cost"] or 0 for row in rows)
        self.stdout.write(f"Total: ${total:.4f} in {days} days")
        unpriced = sum(row["unpriced"] for row in rows)
        if unpriced:
            self.stdout.write(
                f"{unpriced} runs have no price: add the model to "
                "apps/ai_core/prices.py."
            )
