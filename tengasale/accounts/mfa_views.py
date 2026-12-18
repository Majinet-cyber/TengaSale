"""Two-step sign-in screens: the code step after the password, setting up an
authenticator app, recovery codes and re-confirming identity before
sensitive actions. All pages are no-store."""
from __future__ import annotations

import time
from functools import wraps
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth import login as auth_login
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import login_security, mfa

PENDING_KEY = "tenga_mfa_pending"
PENDING_SECONDS = 5 * 60
CODES_KEY = "tenga_mfa_new_codes"
MFA_OK_KEY = "tenga_mfa_ok"
GENERIC_CODE_ERROR = "That code did not work. Check the time on your phone and try the newest code."


class CodeForm(forms.Form):
    code = forms.CharField(max_length=20, widget=forms.TextInput(attrs={
        "inputmode": "numeric", "autocomplete": "one-time-code", "pattern": "[0-9 ]*",
        "autofocus": True, "placeholder": "123 456", "class": "tp-code-input",
    }))


class RecoveryForm(forms.Form):
    recovery_code = forms.CharField(max_length=20, widget=forms.TextInput(attrs={"autocomplete": "off", "placeholder": "ABCD-EFGH"}))


def begin_second_step(request, user, next_url):
    request.session[PENDING_KEY] = {
        "uid": user.pk,
        "backend": getattr(user, "backend", "django.contrib.auth.backends.ModelBackend"),
        "at": int(time.time()),
        "next": next_url or "",
    }
    return redirect("mfa_verify")


def _pending_user(request):
    pending = request.session.get(PENDING_KEY)
    if not pending or time.time() - pending.get("at", 0) > PENDING_SECONDS:
        request.session.pop(PENDING_KEY, None)
        return None, None
    user = get_user_model().objects.filter(pk=pending["uid"], is_active=True).first()
    return user, pending


def _finish_login(request, user, pending):
    from .views import success_url_for

    next_url = pending.get("next", "")
    request.session.pop(PENDING_KEY, None)
    auth_login(request, user, backend=pending["backend"])
    mfa.mark_fresh(request)
    request.session[MFA_OK_KEY] = True
    return redirect(success_url_for(user, next_url))


@never_cache
@require_http_methods(["GET", "POST"])
def mfa_verify(request):
    user, pending = _pending_user(request)
    if user is None:
        messages.info(request, "Your sign-in took too long. Please enter your details again.")
        return redirect("login")
    ip = login_security.client_ip(request)
    throttle_name = f"mfa:{user.pk}"
    use_recovery = request.GET.get("recovery") == "1" or "recovery_code" in request.POST
    form = RecoveryForm(request.POST or None) if use_recovery else CodeForm(request.POST or None)
    error = ""
    if request.method == "POST":
        from .models import LoginEvent

        if login_security.is_throttled(throttle_name, ip):
            error = "Too many wrong codes. Wait 15 minutes and try again."
            login_security.audit(LoginEvent.RESULT_THROTTLED, request=request, user=user)
        elif form.is_valid():
            if use_recovery:
                ok = mfa.use_recovery_code(user, form.cleaned_data["recovery_code"])
            else:
                device = user.mfa_device
                ok = mfa.verify_totp(device, form.cleaned_data["code"])
            if ok:
                login_security.clear_failures(throttle_name, ip)
                response = _finish_login(request, user, pending)
                if use_recovery:
                    left = mfa.recovery_codes_left(user)
                    messages.warning(request, f"You used a recovery code. {left} left. Make new ones in Sign-in security if you are running low.")
                return response
            login_security.record_failure(throttle_name, ip)
            login_security.audit(LoginEvent.RESULT_FAILED, request=request, user=user)
            error = "That recovery code did not work." if use_recovery else GENERIC_CODE_ERROR
        else:
            error = "Enter the code."
    return render(request, "accounts/mfa_verify.html", {"form": form, "error": error, "use_recovery": use_recovery})


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def mfa_setup(request):
    if mfa.has_mfa(request.user):
        return redirect("security_settings")
    from .models import MFADevice

    # Reloading keeps the same key, so a code already scanned still works;
    # "Start again" issues a new one.
    device = MFADevice.objects.filter(user=request.user).first()
    if device is None or (request.method == "GET" and request.GET.get("restart") == "1"):
        device = mfa.start_enrolment(request.user) if device is None else _restart(device)
    form = CodeForm(request.POST or None)
    form.fields["code"].widget.attrs.pop("autofocus", None)  # the QR step comes first
    error = ""
    if request.method == "POST" and form.is_valid():
        codes = mfa.confirm_enrolment(device, form.cleaned_data["code"])
        if codes:
            from core.models import AuditLog

            AuditLog.objects.create(user=request.user, action="mfa_enabled", object_type="User", object_id=str(request.user.pk))
            mfa.revoke_sessions(request.user, keep_session_key=request.session.session_key)
            request.session[MFA_OK_KEY] = True
            request.session[CODES_KEY] = codes
            mfa.mark_fresh(request)
            return redirect("mfa_recovery_codes")
        error = GENERIC_CODE_ERROR
    elif request.method == "POST":
        error = "Enter the 6-digit code from your app."
    uri = mfa.provisioning_uri(device)
    return render(request, "accounts/mfa_setup.html", {
        "form": form, "error": error, "qr_svg": mfa.qr_svg(uri), "otpauth_uri": uri,
        "manual_key": mfa.manual_key(device), "required": mfa.required_for(request.user),
    })


@never_cache
@login_required
def mfa_recovery_codes(request):
    codes = request.session.pop(CODES_KEY, None)
    if not codes:
        return redirect("security_settings")
    return render(request, "accounts/mfa_recovery_codes.html", {"codes": codes, "next_url": _home(request.user)})


def _home(user):
    from .utils import role_redirect_url

    return role_redirect_url(user)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def security_settings(request):
    from core.models import AuditLog

    enabled = mfa.has_mfa(request.user)
    if request.method == "POST":
        action = request.POST.get("action")
        if not mfa.is_fresh(request):
            return redirect(f"{reverse('reauthenticate')}?{urlencode({'next': reverse('security_settings')})}")
        if action == "new_codes" and enabled:
            request.session[CODES_KEY] = mfa.new_recovery_codes(request.user)
            AuditLog.objects.create(user=request.user, action="mfa_recovery_codes_regenerated", object_type="User", object_id=str(request.user.pk))
            return redirect("mfa_recovery_codes")
        if action == "turn_off" and enabled:
            if mfa.required_for(request.user):
                messages.error(request, "Two-step sign-in is required for your role and cannot be turned off.")
            else:
                mfa.reset_mfa(request.user)
                request.session.pop(MFA_OK_KEY, None)
                AuditLog.objects.create(user=request.user, action="mfa_disabled", object_type="User", object_id=str(request.user.pk))
                messages.success(request, "Two-step sign-in is off.")
            return redirect("security_settings")
        if action == "sign_out_others":
            count = mfa.revoke_sessions(request.user, keep_session_key=request.session.session_key)
            AuditLog.objects.create(user=request.user, action="sessions_revoked_self", object_type="User", object_id=str(request.user.pk), detail={"count": count})
            messages.success(request, "Signed out everywhere else." if count else "You were not signed in anywhere else.")
            return redirect("security_settings")
    from .models import LoginEvent

    return render(request, "accounts/security_settings.html", {
        "enabled": enabled,
        "required": mfa.required_for(request.user),
        "codes_left": mfa.recovery_codes_left(request.user) if enabled else 0,
        "other_sessions": max(len(mfa.active_sessions(request.user)) - 1, 0),
        "recent": LoginEvent.objects.filter(user=request.user).exclude(result=LoginEvent.RESULT_LOGOUT)[:8],
        "home_url": _home(request.user),
    })


class ReauthForm(forms.Form):
    password = forms.CharField(widget=forms.PasswordInput(attrs={"autocomplete": "current-password", "autofocus": True}))
    code = forms.CharField(max_length=20, required=False, widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "one-time-code"}))


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def reauthenticate(request):
    """Confirm it is still you before a sensitive action."""
    from django.utils.http import url_has_allowed_host_and_scheme

    from .models import LoginEvent

    next_url = request.POST.get("next") or request.GET.get("next") or _home(request.user)
    if not url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        next_url = _home(request.user)
    needs_code = mfa.has_mfa(request.user)
    form = ReauthForm(request.POST or None)
    error = ""
    ip = login_security.client_ip(request)
    throttle_name = f"reauth:{request.user.pk}"
    if request.method == "POST":
        if login_security.is_throttled(throttle_name, ip):
            error = "Too many attempts. Wait 15 minutes and try again."
        elif form.is_valid():
            ok = authenticate(request, username=request.user.get_username(), password=form.cleaned_data["password"]) is not None
            if ok and needs_code:
                ok = mfa.verify_totp(request.user.mfa_device, form.cleaned_data.get("code", ""))
            if ok:
                login_security.clear_failures(throttle_name, ip)
                mfa.mark_fresh(request)
                return redirect(next_url)
            login_security.record_failure(throttle_name, ip)
            login_security.audit(LoginEvent.RESULT_FAILED, request=request, user=request.user)
            error = "That did not match. Try again."
    return render(request, "accounts/reauthenticate.html", {"form": form, "error": error, "needs_code": needs_code, "next": next_url})


def recent_auth_required(view_func):
    """For sensitive actions: a POST needs a password (and code) check from
    the last FRESH_AUTH_SECONDS; otherwise the person confirms first."""

    @wraps(view_func)
    def wrapped(request, *args, **kwargs):
        if request.method == "POST" and not mfa.is_fresh(request):
            messages.info(request, "Confirm it's you to continue. Nothing was changed.")
            return redirect(f"{reverse('reauthenticate')}?{urlencode({'next': request.get_full_path()})}")
        return view_func(request, *args, **kwargs)

    return wrapped


class MFAEnforcementMiddleware:
    """People whose role requires two-step sign-in are sent to set it up
    before they can open anything else. Never blocks signing out."""

    ALLOWED_PREFIXES = (
        "/accounts/", "/static/", "/media/", "/api/app-version/", "/healthz/", "/readyz/", "/favicon",
        "/manifest", "/sw.js", "/offline",
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if (
            user is not None
            and user.is_authenticated
            and not request.session.get(MFA_OK_KEY)
            and not request.path.startswith(self.ALLOWED_PREFIXES)
        ):
            # Checked once per session; a role change signs the person out.
            if mfa.has_mfa(user) or not mfa.required_for(user):
                request.session[MFA_OK_KEY] = True
            else:
                if request.headers.get("x-requested-with") == "XMLHttpRequest" or request.path.startswith("/api/"):
                    from django.http import JsonResponse

                    return JsonResponse({"detail": "Set up two-step sign-in to continue."}, status=403)
                return redirect("mfa_setup")
        return self.get_response(request)


def _restart(device):
    device.delete()
    return mfa.start_enrolment(device.user)
