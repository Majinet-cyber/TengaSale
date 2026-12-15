from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from momentum.services import sync


class Command(BaseCommand):
    help = "Bring Momentum awards into line with verified records. Idempotent; creates no money."

    def handle(self, *args, **options):
        users = get_user_model().objects.filter(financingapplication__isnull=False).distinct()
        for user in users:
            sync(user)
        self.stdout.write(f"Momentum checked for {users.count()} merchants.")
