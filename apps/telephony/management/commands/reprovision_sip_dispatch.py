"""Bring SIP objects created by earlier releases up to date on LiveKit.

Rules created before agent dispatch moved onto them bring no agent, so calls
on those trunks would ring an empty room until this has run.
"""

from asgiref.sync import async_to_sync
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.telephony.models import SipTrunk
from apps.telephony.services.livekit.control import get_livekit_control


class Command(BaseCommand):
    help = "Add agent dispatch to SIP rules and restrict Twilio inbound trunks."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true", help="List changes without making them."
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        control = get_livekit_control()
        if control is None and not dry_run:
            raise CommandError("LiveKit is not configured.")

        trunks = list(
            SipTrunk.objects.filter(status=SipTrunk.Status.ACTIVE)
            .exclude(livekit_dispatch_rule_id="")
            .order_by("created_at")
        )

        if dry_run:
            self.stdout.write("Dry run: nothing will change.")

        failed = 0
        for trunk in trunks:
            try:
                self._update(control, trunk, dry_run)
            except Exception as exc:  # noqa: BLE001 - try the other trunks
                failed += 1
                self.stderr.write(f"{trunk.name}: failed ({exc})")

        self.stdout.write(f"{len(trunks)} trunk(s) checked, {failed} failed.")

        if failed:
            raise CommandError("Some trunks were not updated.")

    def _update(self, control, trunk: SipTrunk, dry_run: bool) -> None:
        self.stdout.write(
            f"{trunk.name}: add agent dispatch to rule {trunk.livekit_dispatch_rule_id}"
        )

        if not dry_run:
            async_to_sync(control.update_dispatch_rule)(
                trunk.livekit_dispatch_rule_id,
                name=f"{trunk.name}-dispatch",
                trunk_ids=[trunk.livekit_trunk_id],
            )

        if trunk.provider == "twilio" and not trunk.allowed_addresses:
            addresses = list(settings.TWILIO_SIP_SIGNALLING_CIDRS)
            self.stdout.write(f"{trunk.name}: allow only Twilio signalling ranges")

            if not dry_run:
                async_to_sync(control.set_inbound_allowed_addresses)(
                    trunk.livekit_trunk_id, addresses
                )
                trunk.allowed_addresses = addresses
                trunk.save(update_fields=["allowed_addresses", "updated_at"])
        elif not trunk.allowed_addresses and not trunk.auth_username:
            self.stdout.write(
                f"{trunk.name}: WARNING no allowed addresses or digest auth; "
                "recreate this trunk with one of them"
            )
