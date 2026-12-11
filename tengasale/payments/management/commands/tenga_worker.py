"""Tenga background worker: SMS outbox + USSD payment intents.

    python manage.py tenga_worker            # loop forever (Render background worker)
    python manage.py tenga_worker --once     # one pass (cron / manual)
"""
import logging
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Dispatch queued SMS and process USSD payment intents."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Run a single pass and exit.")
        parser.add_argument("--interval", type=float, default=5.0, help="Seconds between passes.")
        parser.add_argument("--no-ussd", action="store_true", help="Skip USSD intent processing.")
        parser.add_argument("--no-sms", action="store_true", help="Skip SMS dispatch.")

    def handle(self, *args, **options):
        while True:
            summary = self.run_pass(options)
            if options["once"]:
                self.stdout.write(str(summary))
                return
            time.sleep(options["interval"])

    def run_pass(self, options):
        close_old_connections()
        summary = {}
        if not options["no_sms"]:
            try:
                from communications.outbox import dispatch_due

                summary["sms_dispatched"] = len(dispatch_due())
            except Exception:
                logger.exception("tenga_worker_sms_pass_failed")
                summary["sms_error"] = True
        if not options["no_ussd"]:
            try:
                from payments.ussd_worker import run_once

                summary.update(run_once())
            except Exception:
                logger.exception("tenga_worker_ussd_pass_failed")
                summary["ussd_error"] = True
        try:
            from payments.at_security import prune_rate_limits

            prune_rate_limits()
        except Exception:
            logger.exception("tenga_worker_prune_failed")
        return summary
