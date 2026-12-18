"""Sign-in throttling and audit.

Failures are counted per (username, client IP) and per client IP in the cache.
After LOGIN_MAX_FAILURES in LOGIN_FAILURE_WINDOW seconds further attempts are
refused with the same neutral message for every account, so the page never
reveals whether an account exists."""
from __future__ import annotations

import hashlib
import logging

from django.conf import settings
from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.core.cache import cache
from django.dispatch import receiver

logger = logging.getLogger("tenga.security")


def _setting(name, default):
    return getattr(settings, name, default)


def client_ip(request) -> str | None:
    if request is None:
        return None
    # Render's proxy appends the address it saw, so the right-most entry is the
    # one a client cannot forge. Without this every visitor shares the proxy IP.
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded and _setting("TRUST_X_FORWARDED_FOR", False):
        ip = forwarded.split(",")[-1].strip()
    else:
        ip = request.META.get("REMOTE_ADDR")
    return ip or None


def _key(kind: str, value: str) -> str:
    digest = hashlib.sha256(value.lower().encode("utf-8", errors="ignore")).hexdigest()[:32]
    return f"login-fail:{kind}:{digest}"


def _keys(username: str, ip: str | None):
    ip = ip or "unknown"
    return [_key("user-ip", f"{username.strip()}|{ip}"), _key("ip", ip)]


def is_throttled(username: str, ip: str | None) -> bool:
    user_ip, ip_key = _keys(username, ip)
    max_user = _setting("LOGIN_MAX_FAILURES", 5)
    max_ip = _setting("LOGIN_MAX_FAILURES_PER_IP", 100)
    return (cache.get(user_ip) or 0) >= max_user or (cache.get(ip_key) or 0) >= max_ip


def record_failure(username: str, ip: str | None) -> None:
    window = _setting("LOGIN_FAILURE_WINDOW", 15 * 60)
    for key in _keys(username, ip):
        if cache.add(key, 1, timeout=window):
            continue
        try:
            cache.incr(key)
        except ValueError:
            cache.set(key, 1, timeout=window)


def clear_failures(username: str, ip: str | None) -> None:
    cache.delete(_keys(username, ip)[0])


def audit(result: str, *, request=None, user=None, username: str = "") -> None:
    from .models import LoginEvent

    try:
        LoginEvent.objects.create(
            user=user if getattr(user, "pk", None) else None,
            username_attempted=(username or getattr(user, "username", "") or "")[:150],
            result=result,
            ip_address=client_ip(request),
            user_agent=(request.META.get("HTTP_USER_AGENT", "") if request else "")[:255],
        )
    except Exception:  # auditing must never break sign-in
        logger.exception("Could not record a login event")


@receiver(user_logged_in, dispatch_uid="tenga-login-audit")
def _on_login(sender, request, user, **kwargs):
    from .models import LoginEvent

    clear_failures(user.get_username(), client_ip(request))
    audit(LoginEvent.RESULT_SUCCESS, request=request, user=user)


@receiver(user_login_failed, dispatch_uid="tenga-login-failed-audit")
def _on_failed(sender, credentials, request=None, **kwargs):
    from .models import LoginEvent

    username = (credentials or {}).get("username", "") or ""
    record_failure(username, client_ip(request))
    audit(LoginEvent.RESULT_FAILED, request=request, username=username)


@receiver(user_logged_out, dispatch_uid="tenga-logout-audit")
def _on_logout(sender, request, user, **kwargs):
    from .models import LoginEvent

    if user is not None:
        audit(LoginEvent.RESULT_LOGOUT, request=request, user=user)
