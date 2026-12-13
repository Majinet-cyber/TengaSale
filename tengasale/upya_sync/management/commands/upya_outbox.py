"""Send due Upya onboarding work. Safe to run from cron/worker repeatedly.

    python manage.py upya_outbox            # process due items
    python manage.py upya_outbox --status   # counts only, no network
"""

from django.core.management.base import BaseCommand
from django.db.models import Count

from core.operating_mode import current_mode, upya_writes_allowed
from upya_sync.models import UpyaOutboxItem


class Command(BaseCommand):
    help = "Process due Upya outbox items (connected mode with writes enabled only)."

    def add_arguments(self, parser):
        parser.add_argument("--status", action="store_true")
        parser.add_argument("--limit", type=int, default=20)

    def handle(self, *args, **opts):
        counts = dict(UpyaOutboxItem.objects.values_list("status").annotate(n=Count("id")))
        self.stdout.write(f"mode={current_mode()} writes_allowed={upya_writes_allowed()} items={counts}")
        if opts["status"]:
            return
        if not upya_writes_allowed():
            self.stdout.write("Upya writes are disabled; nothing sent.")
            return
        from upya_sync.outbox import process_due

        self.stdout.write(str(process_due(limit=opts["limit"])))
