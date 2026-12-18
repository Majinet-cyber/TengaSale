from django import forms
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.views import LoginView, LogoutView
from django.shortcuts import redirect, render
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache

from . import login_security

from .utils import get_user_portal_role, is_hq, is_merchant, is_underwriter, role_redirect_url


THROTTLED_MESSAGE = "Too many sign-in attempts. Wait 15 minutes and try again, or reset your password."


class ThrottledAuthenticationForm(AuthenticationForm):
    """Refuses to check the password while the (username, IP) pair or the IP
    is over the failure limit. The message is the same for every account."""

    def clean(self):
        username = (self.data.get("username") or "").strip()
        ip = login_security.client_ip(self.request)
        if username and login_security.is_throttled(username, ip):
            from .models import LoginEvent

            login_security.audit(LoginEvent.RESULT_THROTTLED, request=self.request, username=username)
            raise forms.ValidationError(THROTTLED_MESSAGE, code="throttled")
        return super().clean()


@method_decorator(never_cache, name="dispatch")
class UserLoginView(LoginView):
    template_name = "accounts/login.html"
    authentication_form = ThrottledAuthenticationForm

    def get_success_url(self):
        redirect_url = self.get_redirect_url()
        if redirect_url and self._redirect_matches_role(redirect_url):
            return redirect_url
        return role_redirect_url(self.request.user)

    def _redirect_matches_role(self, redirect_url):
        try:
            staff_role = getattr(self.request.user.profile.staff_role, "code", "")
        except Exception:
            staff_role = ""
        if staff_role.startswith("recommerce_"):
            return redirect_url.startswith("/recommerce/")
        if redirect_url.startswith("/admin/"):
            return self.request.user.is_staff or self.request.user.is_superuser
        if is_hq(self.request.user):
            return redirect_url.startswith("/tengasale/hq/")
        if is_underwriter(self.request.user):
            return redirect_url.startswith("/tengasale/underwriter/")
        if is_merchant(self.request.user):
            return (
                redirect_url.startswith("/tengasale/merchant/")
                or redirect_url.startswith("/applications/")
                or redirect_url.startswith("/earnings/")
                or redirect_url.startswith("/payments/")
                or redirect_url.startswith("/deals/")
                or redirect_url.startswith("/contracts/")
            )
        return False


class UserLogoutView(LogoutView):
    pass


def no_role(request):
    if get_user_portal_role(request.user):
        return redirect(role_redirect_url(request.user))
    return render(request, "accounts/no_role.html", status=403)
