"""Compare Upya's contracts with PayTrigger's phones. Reads only."""
from django.core.management.base import BaseCommand

from paytrigger.services import reconcile


class Command(BaseCommand):
    help = "Read every PayTrigger phone's state and list differences from Upya. Changes nothing in PayTrigger."

    def handle(self, *args, **options):
        run = reconcile()
        if run.error:
            self.stdout.write(self.style.ERROR(run.error))
        self.stdout.write(f"Phones checked: {run.phones_checked}. Calls used: {run.calls_used}. Differences: {run.issues_found}.")
        for issue in run.issues.all():
            self.stdout.write(f"  {issue.contract_number} {issue.imei}: {issue.get_kind_display()} "
                              f"(Upya: {issue.tenga_value}; PayTrigger: {issue.paytrigger_value})")
