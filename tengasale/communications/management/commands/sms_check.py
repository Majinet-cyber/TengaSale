"""Show whether SMS sending is configured, without printing secrets.

    python manage.py sms_check
    python manage.py sms_check --send-test +265XXXXXXXXX   # one message, needs --yes
"""
from django.core.management.base import BaseCommand, CommandError

from communications.models import SMSLog
from communications.providers import sms_config_status


class Command(BaseCommand):
    help = "Check SMS provider configuration (no secrets are printed)."

    def add_arguments(self, parser):
        parser.add_argument("--send-test", metavar="PHONE", help="Queue and send one test SMS to this number.")
        parser.add_argument("--yes", action="store_true", help="Confirm sending the test SMS.")

    def handle(self, *args, **options):
        status = sms_config_status()
        for key in ("enabled", "provider", "environment", "sender_id", "ready"):
            self.stdout.write(f"{key}: {status[key]}")
        for error in status["errors"]:
            self.stdout.write(self.style.WARNING(f"problem: {error}"))
        counts = {}
        for row in SMSLog.objects.values_list("status", flat=True):
            counts[row] = counts.get(row, 0) + 1
        self.stdout.write(f"outbox: {counts or 'empty'}")
        phone = options.get("send_test")
        if phone:
            if not options["yes"]:
                raise CommandError("Add --yes to send one real test SMS.")
            from communications.outbox import dispatch_one, queue_sms

            sms = queue_sms(phone, "Tenga SMS test. No action needed.", SMSLog.PURPOSE_GENERAL)
            sms = dispatch_one(sms.pk) if sms.status == SMSLog.STATUS_QUEUED else sms
            self.stdout.write(f"test sms id={sms.pk} status={sms.status} provider_id={'yes' if sms.provider_message_id else 'no'} error={sms.error_message or ''}")
