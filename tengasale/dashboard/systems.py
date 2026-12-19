"""What Tenga depends on, as it really stands. "Working" always needs recorded evidence, never just a saved setting."""
import logging

from django.conf import settings
from django.db.models import Max
from django.utils import timezone


def _upya():
    from upya_sync.services import freshness
    from upya_sync.verification import diagnosis, latest_check

    d = diagnosis(latest_check(), freshness())
    return d["level"], d["title"]


def _phone_locking():
    from risk.models import DeviceConnectivitySignal

    from paytrigger.client import reads_enabled
    from paytrigger.models import PayTriggerCallback, PayTriggerReconciliationRun

    if DeviceConnectivitySignal.objects.filter(provider__in=("paytrigger", "upya")).exists():
        return "ok", "Phones are reporting"
    if reads_enabled():
        run = PayTriggerReconciliationRun.objects.filter(finished_at__isnull=False).first()
        if run and run.error:
            return "bad", run.error
        if run and run.issues_found:
            return "warn", f"{run.issues_found} phone{'s' if run.issues_found != 1 else ''} differ from Upya"
        if run or PayTriggerCallback.objects.filter(verified=True).exists():
            return "ok", "Reading phone status"
        return "warn", "Switched on, not tested"
    return "bad", "Not connected to Tenga yet"


def _payments():
    """Customers pay through Upya, so Upya's latest confirmed payment is the evidence."""
    from .today import money_from_upya

    if not money_from_upya():
        return _airtel()
    from upya_sync import reporting
    from upya_sync.services import freshness

    last = reporting.payments().aggregate(at=Max("paid_at"))["at"]
    if not last:
        return "warn", "Through Upya, no confirmed payment yet"
    seen = f"Through Upya, last paid {timezone.localtime(last):%d %b}"
    recent = timezone.now() - last < timezone.timedelta(days=7)
    return ("ok" if recent and not freshness()["is_stale"] else "warn"), seen


def _airtel():
    from portal.models import PaymentTransaction

    last = PaymentTransaction.objects.filter(status="paid").aggregate(at=Max("paid_at"))["at"]
    seen = f"last payment {timezone.localtime(last):%d %b}" if last else "no confirmed payment yet"
    if not getattr(settings, "AIRTEL_COLLECTIONS_ENABLED", False):
        return "bad", f"Collections are off, {seen}"
    if getattr(settings, "AIRTEL_DRY_RUN", True) or not getattr(settings, "AIRTEL_PRODUCTION_ENABLED", False):
        return "warn", f"Test mode, {seen}"
    return ("ok" if last else "warn"), f"Collections are on, {seen}"


def _credit():
    from risk.automation import current_policy
    from risk.credit_models import AutomationControl

    c = AutomationControl.objects.filter(pk=1).first() or AutomationControl()
    if c.paused:
        return "warn", "Paused"
    if c.mode == c.MANUAL:
        return "plain", "Manual, people decide everything"
    if not current_policy():
        return "warn", f"{c.get_mode_display()} at {c.routing_percent}%, no policy published"
    return "ok", f"{c.get_mode_display()} at {c.routing_percent}%"


CHECKS = [
    ("upya", "Upya", "link-45deg", "upya_health", "operations", _upya),
    ("locking", "PayTrigger", "phone", "hq_paytrigger", "devices", _phone_locking),
    ("payments", "Payments", "wallet2", "hq_payment_collections", "payments", _payments),
    ("credit", "Credit automation", "layers", "hq_auto_approval", "underwriting", _credit),
]
WORDS = {"ok": "Working", "warn": "Check", "bad": "Not working", "plain": "Off"}


def systems(can) -> list[dict]:
    """One row per system this person may open. A check that fails says so instead of vanishing."""


    out = []
    for key, label, icon, url, module, check in CHECKS:
        if not can[module]:
            continue
        try:
            level, text = check()
        except Exception:
            logging.getLogger(__name__).exception("System status failed: %s", key)
            level, text = "warn", "Status could not be read"
        out.append({"key": key, "label": label, "icon": icon, "url": url, "level": level, "text": text, 
                    "words": "Not connected" if key == "locking" and level == "bad" else WORDS[level]})
    return out
