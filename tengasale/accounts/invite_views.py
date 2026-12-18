"""Accepting a staff invitation: choose a username and password, then set
up two-step sign-in."""
from django import forms
from django.contrib.auth import login as auth_login
from django.contrib.auth import password_validation
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import invitations, mfa


class AcceptForm(forms.Form):
    full_name = forms.CharField(max_length=150, label="Full name")
    username = forms.RegexField(regex=r"^[\w.@+-]{3,150}$", max_length=150, label="Username",
                                error_messages={"invalid": "Use 3 or more letters, numbers or . @ + - _"},
                                widget=forms.TextInput(attrs={"autocomplete": "username"}))
    password1 = forms.CharField(label="Password", widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))
    password2 = forms.CharField(label="Password again", widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))

    def clean(self):
        data = super().clean()
        p1, p2 = data.get("password1"), data.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", "The two passwords do not match.")
        elif p1:
            try:
                password_validation.validate_password(p1)
            except forms.ValidationError as error:
                self.add_error("password1", error)
        return data


@never_cache
@require_http_methods(["GET", "POST"])
def invite_accept(request, token):
    invitation = invitations.find_open(token)
    if invitation is None:
        return render(request, "accounts/invite_invalid.html", status=410)
    if request.user.is_authenticated:
        return render(request, "accounts/invite_invalid.html", {"signed_in": True}, status=409)
    initial = {"full_name": invitation.full_name, "username": invitation.email.split("@")[0]}
    form = AcceptForm(request.POST or None, initial=initial)
    error = ""
    if request.method == "POST" and form.is_valid():
        try:
            user, _ = invitations.accept(token, username=form.cleaned_data["username"], password=form.cleaned_data["password1"],
                                         full_name=form.cleaned_data["full_name"])
        except invitations.InvitationError as exc:
            error = str(exc)
        else:
            from core.models import AuditLog

            AuditLog.objects.create(user=user, action="staff_invitation_accepted", object_type="StaffInvitation",
                                    object_id=str(invitation.pk), detail={"role": invitation.role})
            auth_login(request, user, backend="django.contrib.auth.backends.ModelBackend")
            mfa.mark_fresh(request)
            return redirect("mfa_setup")
    from .forms import ROLE_LABELS

    return render(request, "accounts/invite_accept.html", {
        "form": form, "error": error, "invitation": invitation, "role_label": ROLE_LABELS.get(invitation.role, invitation.role),
    })
