from django.conf import settings
from django.contrib.auth import views as auth_views
from django.urls import path
from django.views.decorators.cache import never_cache

from . import invite_views, mfa_views
from .views import UserLoginView, UserLogoutView, no_role

urlpatterns = [
    path("login/", UserLoginView.as_view(), name="login"),
    path("logout/", UserLogoutView.as_view(), name="logout"),
    path("no-role/", no_role, name="no_role"),
    path("two-step/", mfa_views.mfa_verify, name="mfa_verify"),
    path("two-step/setup/", mfa_views.mfa_setup, name="mfa_setup"),
    path("two-step/recovery-codes/", mfa_views.mfa_recovery_codes, name="mfa_recovery_codes"),
    path("security/", mfa_views.security_settings, name="security_settings"),
    path("confirm/", mfa_views.reauthenticate, name="reauthenticate"),
    path("invite/<str:token>/", invite_views.invite_accept, name="invite_accept"),
    path(
        "password-reset/",
        never_cache(auth_views.PasswordResetView.as_view(
            template_name="accounts/password_reset.html",
            email_template_name="accounts/password_reset_email.html",
            subject_template_name="accounts/password_reset_subject.txt",
            extra_email_context={"tenga_motto": settings.TENGA_MOTTO},
            success_url="/accounts/password-reset/done/",
        )),
        name="password_reset",
    ),
    path(
        "password-reset/done/",
        never_cache(auth_views.PasswordResetDoneView.as_view(
            template_name="accounts/password_reset_done.html",
        )),
        name="password_reset_done",
    ),
    path(
        "reset/<uidb64>/<token>/",
        never_cache(auth_views.PasswordResetConfirmView.as_view(
            template_name="accounts/password_reset_confirm.html",
            success_url="/accounts/reset/done/",
        )),
        name="password_reset_confirm",
    ),
    path(
        "reset/done/",
        never_cache(auth_views.PasswordResetCompleteView.as_view(
            template_name="accounts/password_reset_complete.html",
        )),
        name="password_reset_complete",
    ),
]
