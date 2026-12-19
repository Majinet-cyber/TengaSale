"""Enforce enterprise roles on every HQ page, on the server.

Runs after authentication and two-step checks. Hiding a menu item is never the
control: a page a role does not grant answers 403 even when typed by hand, and
a read-only role cannot send any change (POST, PUT, PATCH, DELETE) to HQ.
"""
from django.shortcuts import render

from . import roles

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
OWN_RECORD = {"hq_beam_seen"}  # saves only the person's own "seen" mark, so read-only roles may send it
ALWAYS_ALLOWED = {"role_switch", "logout", "mfa_verify", "mfa_setup"}


class HQRoleGuardMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated or not roles.is_hq_route(request):
            return None
        name = request.resolver_match.url_name or ""
        if name in ALWAYS_ALLOWED:
            return None
        if not roles.may_open_hq_route(user, roles.route_key(request), request):
            return self._refuse(request, "Your role does not include this page.")
        if request.method not in SAFE_METHODS and name not in OWN_RECORD and roles.is_read_only(user, request):
            return self._refuse(request, "Your role can view HQ but not change anything.")
        return None

    @staticmethod
    def _refuse(request, reason):
        from .utils import role_redirect_url

        return render(request, "accounts/role_forbidden.html",
                      {"dashboard_url": role_redirect_url(request.user), "reason": reason}, status=403)
