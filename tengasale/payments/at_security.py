"""Africa's Talking callback origin checks and shared rate limiting.

Africa's Talking does not sign USSD or SMS callbacks, so Tenga does not
pretend to verify a signature. Two documented-style controls are used:

* a long random token in the callback URL query string (?token=...),
  compared in constant time, and
* an optional allowlist of source IPs (AFRICASTALKING_CALLBACK_IPS).

If neither is configured, callbacks are accepted only with DEBUG on. In
production the USSD menu then answers "not available" instead of revealing
account data to an unauthenticated caller who could spoof phoneNumber.
"""
from __future__ import annotations

import hmac
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from .callback_diagnostics import extract_callback_source_ip
from .models import USSDRateLimit


def callback_auth_configured():
    return bool(getattr(settings, "AFRICASTALKING_CALLBACK_TOKEN", "") or getattr(settings, "AFRICASTALKING_CALLBACK_IPS", []))


def callback_is_authentic(request):
    """True when the request passes every configured control."""
    token = getattr(settings, "AFRICASTALKING_CALLBACK_TOKEN", "")
    allowed_ips = getattr(settings, "AFRICASTALKING_CALLBACK_IPS", [])
    if not token and not allowed_ips:
        return bool(getattr(settings, "DEBUG", False))
    if token:
        supplied = request.GET.get("token", "")
        if not supplied or not hmac.compare_digest(supplied.encode(), token.encode()):
            return False
    if allowed_ips:
        headers = {key: value for key, value in request.headers.items()}
        source_ip = extract_callback_source_ip(headers, request.META.get("REMOTE_ADDR", ""))
        if source_ip not in allowed_ips:
            return False
    return True


def hit_rate_limit(key, limit, window_seconds, now=None):
    """Count one hit; return True when the caller is now over the limit.

    Fixed windows stored in the database, so every gunicorn worker and
    thread shares the count (the default cache is per process).
    """
    if limit <= 0:
        return False
    now = now or timezone.now()
    epoch = int(now.timestamp())
    window_start = datetime.fromtimestamp(epoch - epoch % window_seconds, tz=dt_timezone.utc)
    key = key[:120]
    updated = USSDRateLimit.objects.filter(key=key, window_start=window_start).update(count=F("count") + 1)
    if not updated:
        try:
            with transaction.atomic():
                USSDRateLimit.objects.create(key=key, window_start=window_start, count=1)
        except IntegrityError:
            USSDRateLimit.objects.filter(key=key, window_start=window_start).update(count=F("count") + 1)
    count = USSDRateLimit.objects.filter(key=key, window_start=window_start).values_list("count", flat=True).first() or 0
    return count > limit


def rate_count(key, window_seconds, now=None):
    now = now or timezone.now()
    epoch = int(now.timestamp())
    window_start = datetime.fromtimestamp(epoch - epoch % window_seconds, tz=dt_timezone.utc)
    return USSDRateLimit.objects.filter(key=key[:120], window_start=window_start).values_list("count", flat=True).first() or 0


def prune_rate_limits(older_than=timedelta(days=2)):
    return USSDRateLimit.objects.filter(window_start__lt=timezone.now() - older_than).delete()[0]
