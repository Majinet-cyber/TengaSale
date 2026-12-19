"""Bring every contract's days-late figure up to date from its due date. Safe to run any time."""
from django.core.management.base import BaseCommand

from portal.services import refresh_days_late


class Command(BaseCommand):
    help = "Recompute analytics_days_late for all contracts from their due dates."

    def handle(self, *args, **options):
        late = refresh_days_late()
        self.stdout.write(f"Days late refreshed. Open contracts past due: {late}.")
