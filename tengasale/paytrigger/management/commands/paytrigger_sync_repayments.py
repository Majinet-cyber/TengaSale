"""Pass Upya's payments and payoffs to PayTrigger. Held, not sent, while commands are off."""
from django.core.management.base import BaseCommand

from paytrigger.services import sync_repayments


class Command(BaseCommand):
    help = "Queue PayTrigger repayment updates and removals from Upya's figures."

    def handle(self, *args, **options):
        self.stdout.write(str(sync_repayments()))
