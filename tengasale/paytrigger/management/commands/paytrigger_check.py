"""Check the PayTrigger connection with reads only: licences and the company's lock settings."""
from django.core.management.base import BaseCommand

from paytrigger.client import PayTriggerClient, base_url, command_allowed, live_commands, reads_enabled, test_imeis


class Command(BaseCommand):
    help = "Read PayTrigger's licence count and company settings. Changes nothing."

    def handle(self, *args, **options):
        self.stdout.write(f"Address: {base_url()}")
        self.stdout.write(f"Reads switched on: {reads_enabled()}")
        self.stdout.write(f"Live commands: {live_commands()}  Test phones: {len(test_imeis())}")
        if not reads_enabled():
            self.stdout.write(self.style.WARNING("Set PAYTRIGGER_API_KEY and PAYTRIGGER_ENABLED=true to check."))
            return
        client = PayTriggerClient()
        lic = client.license()
        if not lic.ok:
            self.stdout.write(self.style.ERROR(f"Licence check failed: {lic.plain_error} (code {lic.code})"))
            return
        data = lic.data or {}
        self.stdout.write(self.style.SUCCESS(
            f"Licences: {data.get('remainingAmountOfLicense')} left of {data.get('totalAmountOfLicense')}"
            f" ({data.get('amountUsedOfLicense')} used)"))
        cfg = client.company_config()
        if cfg.ok and isinstance(cfg.data, dict):
            self.stdout.write("Company settings fields: " + ", ".join(sorted(cfg.data)))
        else:
            self.stdout.write(self.style.WARNING(f"Company settings not read: {cfg.plain_error}"))
