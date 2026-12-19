"""Ask Upya to count each kind of record (read-only) and store what it answered.

    python manage.py upya_verify                  # non-zero exit when not verified
    python manage.py upya_verify --trigger deploy # always exits 0, for the build
"""
from django.core.management.base import BaseCommand, CommandError

from upya_sync.verification import rows, run_check


class Command(BaseCommand):
    help = "Verify the Upya connection with read-only counts."

    def add_arguments(self, parser):
        parser.add_argument("--trigger", default="command", choices=["command", "deploy"])

    def handle(self, *args, trigger="command", **options):
        check = run_check(trigger=trigger)
        for row in rows(check):
            detail = f"{row['count']} records" if row["ok"] else f"{row['code']}: {row['message']}"
            self.stdout.write(f"upya_verify {row['key']}: {'ok' if row['ok'] else 'FAILED'} {detail}")
        for hint in check.results["setup"]["hints"]:
            self.stdout.write(f"upya_verify hint: {hint}")
        self.stdout.write(f"upya_verify result: {'VERIFIED' if check.ok else 'NOT VERIFIED'}")
        if not check.ok and trigger != "deploy":
            raise CommandError("Upya is not verified.")
