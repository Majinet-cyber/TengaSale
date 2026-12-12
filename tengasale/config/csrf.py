"""Friendly handling of CSRF failures.

A sign-in or payment form left open after the session changed (signed in on
another tab, logged out, cookie expired) carries an outdated token. Instead of
Django's bare "403 CSRF verification failed", send the visitor back to a fresh
copy of the page with an explanation. Nothing from the rejected POST is kept or
logged (it may hold a password)."""
import logging
from urllib.parse import urlencode

from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

logger = logging.getLogger("tengasale.security")


def csrf_failure(request, reason=""):
    logger.warning("CSRF failure on %s (%s)", request.path, reason)
    login_url = reverse("login")
    if request.path == login_url:
        params = {"expired": "1"}
        nxt = request.POST.get("next") or request.GET.get("next")
        if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
            params["next"] = nxt
        return redirect(f"{login_url}?{urlencode(params)}")
    retry = request.path if url_has_allowed_host_and_scheme(request.path, allowed_hosts={request.get_host()}) else "/"
    return render(request, "public/csrf_failure.html", {"retry_url": retry}, status=403)
