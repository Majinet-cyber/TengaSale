"""
Read-only portfolio sync from Upya.

    python manage.py upya_sync            # incremental (full on first run)
    python manage.py upya_sync --full     # walk every page again

Schedule it (e.g. a Render cron job every 30 minutes). Exit code is non-zero
when the run fails, so the scheduler can alert.
"""
from django.core.management.base import BaseCommand, CommandError

from upya_sync.client import manage_configured
from upya_sync.services import SyncAlreadyRunning, run_sync


class Command(BaseCommand):
    help = "Synchronise contracts, devices and payments from Upya (read-only)."

    def add_arguments(self, parser):
        parser.add_argument("--full", action="store_true")
        parser.add_argument("--per-page", type=int, default=1000)

    def handle(self, *args, full=False, per_page=1000, **options):
        if not manage_configured():
            raise CommandError("UPYA_MANAGE_USERNAME / UPYA_MANAGE_PASSWORD are not set.")
        try:
            run = run_sync(full=full, trigger="command", per_page=per_page)
        except SyncAlreadyRunning as exc:
            self.stdout.write(self.style.WARNING(str(exc)))
            return
        for collection, tally in run.counts.items():
            self.stdout.write(f"{collection}: {tally}")
        for err in run.errors:
            self.stderr.write(err)
        msg = f"{run.get_mode_display()} {run.status} in {run.duration_seconds}s ({run.requests_made} requests)"
        if run.status == "failed":
            raise CommandError(msg)
        self.stdout.write(self.style.SUCCESS(msg))
