"""Two-step sign-in, invitations, permissions and the HQ security centre.
Synthetic accounts and addresses only; email uses Django's test outbox."""
import re
import time

import pyotp
import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts import invitations, mfa
from accounts.models import MFADevice, MFARecoveryCode, StaffInvitation
from accounts.utils import assign_role
from core.models import AuditLog

pytestmark = pytest.mark.security
User = get_user_model()
PASSWORD = "Synthetic-Pass-2026!"


def make_user(username, role=None, **extra):
    user = User.objects.create_user(username, password=PASSWORD, **extra)
    if role:
        assign_role(user, role)
    return user


def enrol(user):
    device = mfa.start_enrolment(user)
    secret = mfa.decrypt_secret(device.secret_encrypted)
    codes = mfa.confirm_enrolment(device, pyotp.TOTP(secret).now())
    device.refresh_from_db()
    return device, secret, codes


def fresh(client):
    session = client.session
    session[mfa.FRESH_AUTH_KEY] = int(time.time())
    session.save()


class TotpServiceTests(TestCase):
    def test_secret_is_encrypted_at_rest(self):
        user = make_user("enc-user")
        device = mfa.start_enrolment(user)
        secret = mfa.decrypt_secret(device.secret_encrypted)
        self.assertNotIn(secret, device.secret_encrypted)
        self.assertEqual(len(secret), 32)

    def test_code_cannot_be_replayed(self):
        user = make_user("replay-user")
        device, secret, _ = enrol(user)
        now = time.time() + 90  # a step after the one used to confirm
        code = pyotp.TOTP(secret).at(now)
        self.assertTrue(mfa.verify_totp(device, code, now=now))
        self.assertFalse(mfa.verify_totp(device, code, now=now))

    def test_wrong_and_malformed_codes_fail(self):
        user = make_user("wrong-user")
        device, _, _ = enrol(user)
        for code in ("000000", "12345", "abcdef", ""):
            self.assertFalse(mfa.verify_totp(device, code, now=time.time() + 300))

    def test_recovery_codes_are_hashed_and_single_use(self):
        user = make_user("recovery-user")
        _, _, codes = enrol(user)
        self.assertEqual(len(codes), 10)
        stored = MFARecoveryCode.objects.filter(user=user).values_list("code_hash", flat=True)
        for code in codes:
            self.assertNotIn(code, stored)
        self.assertTrue(mfa.use_recovery_code(user, codes[0].lower()))
        self.assertFalse(mfa.use_recovery_code(user, codes[0]))
        self.assertEqual(mfa.recovery_codes_left(user), 9)


class TwoStepLoginTests(TestCase):
    def setUp(self):
        self.user = make_user("two-step", "merchant")
        self.device, self.secret, self.codes = enrol(self.user)

    def test_password_alone_does_not_sign_in(self):
        response = self.client.post(reverse("login"), {"username": "two-step", "password": PASSWORD})
        self.assertRedirects(response, reverse("mfa_verify"), fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(self.client.get(reverse("merchant_dashboard")).status_code, 302)

    def test_correct_code_signs_in(self):
        self.client.post(reverse("login"), {"username": "two-step", "password": PASSWORD})
        code = pyotp.TOTP(self.secret).at(time.time() + 30)
        response = self.client.post(reverse("mfa_verify"), {"code": code})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.user.pk)

    def test_wrong_codes_are_throttled(self):
        self.client.post(reverse("login"), {"username": "two-step", "password": PASSWORD})
        for _ in range(5):
            self.client.post(reverse("mfa_verify"), {"code": "000000"})
        code = pyotp.TOTP(self.secret).at(time.time() + 30)
        response = self.client.post(reverse("mfa_verify"), {"code": code})
        self.assertContains(response, "Too many wrong codes")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_recovery_code_signs_in_once(self):
        self.client.post(reverse("login"), {"username": "two-step", "password": PASSWORD})
        response = self.client.post(reverse("mfa_verify"), {"recovery_code": self.codes[0]})
        self.assertEqual(response.status_code, 302)
        self.assertIn("_auth_user_id", self.client.session)

    def test_verify_without_password_step_goes_back_to_login(self):
        response = self.client.get(reverse("mfa_verify"))
        self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)

    def test_admin_login_goes_through_tenga_login(self):
        response = self.client.get("/admin/login/")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith("/accounts/login/"))

    def test_pages_are_not_cached(self):
        self.client.post(reverse("login"), {"username": "two-step", "password": PASSWORD})
        self.assertIn("no-store", self.client.get(reverse("mfa_verify")).headers["Cache-Control"])


@override_settings(MFA_REQUIRED_ROLES="hq")
class EnforcementTests(TestCase):
    def test_required_role_must_set_up_but_is_not_locked_out(self):
        hq = make_user("needs-mfa", "hq")
        self.client.force_login(hq)
        response = self.client.get(reverse("hq_dashboard"))
        self.assertRedirects(response, reverse("mfa_setup"), fetch_redirect_response=False)
        setup = self.client.get(reverse("mfa_setup"))
        self.assertContains(setup, "<svg")
        self.assertContains(setup, "otpauth://totp/")
        device = MFADevice.objects.get(user=hq)
        code = pyotp.TOTP(mfa.decrypt_secret(device.secret_encrypted)).now()
        done = self.client.post(reverse("mfa_setup"), {"code": code})
        self.assertRedirects(done, reverse("mfa_recovery_codes"), fetch_redirect_response=False)
        codes_page = self.client.get(reverse("mfa_recovery_codes"))
        self.assertEqual(len(re.findall(r"<li>[A-Z2-9]{4}-[A-Z2-9]{4}</li>", codes_page.content.decode())), 10)
        self.assertRedirects(self.client.get(reverse("mfa_recovery_codes")), reverse("security_settings"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("hq_dashboard")).status_code, 200)

    def test_other_roles_are_not_forced(self):
        merchant = make_user("no-mfa-needed", "merchant")
        self.client.force_login(merchant)
        self.assertEqual(self.client.get(reverse("merchant_dashboard")).status_code, 200)

    def test_reloading_setup_keeps_the_same_key(self):
        hq = make_user("reload-hq", "hq")
        self.client.force_login(hq)
        first = self.client.get(reverse("mfa_setup")).context["manual_key"]
        second = self.client.get(reverse("mfa_setup")).context["manual_key"]
        self.assertEqual(first, second)


class InvitationTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("sec-admin", "admin@example.test", PASSWORD)
        assign_role(self.admin, "hq")
        self.hq = make_user("plain-hq", "hq")

    def test_full_invitation_journey(self):
        self.client.force_login(self.hq)
        fresh(self.client)
        response = self.client.post(reverse("hq_security"), {"action": "invite", "email": "New.Person@Example.test", "role": "underwriter", "full_name": "New Person"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        body = mail.outbox[0].body
        link = re.search(r"https?://\S+/accounts/invite/(\S+)/", body)
        self.assertIsNotNone(link)
        self.assertNotIn(PASSWORD, body)
        invitation = StaffInvitation.objects.get()
        self.assertNotIn(link.group(1), invitation.token_hash)
        self.client.logout()
        token = link.group(1)
        page = self.client.get(reverse("invite_accept", args=[token]))
        self.assertContains(page, "Underwriter")
        done = self.client.post(reverse("invite_accept", args=[token]), {
            "full_name": "New Person", "username": "new.person", "password1": "Brand-New-Pass-77", "password2": "Brand-New-Pass-77"})
        self.assertRedirects(done, reverse("mfa_setup"), fetch_redirect_response=False)
        user = User.objects.get(username="new.person")
        self.assertEqual(user.email, "new.person@example.test")
        self.assertEqual(user.profile.role, "underwriter")
        self.client.logout()
        # Single use.
        self.assertEqual(self.client.get(reverse("invite_accept", args=[token])).status_code, 410)

    def test_plain_hq_cannot_invite_to_hq(self):
        with self.assertRaises(invitations.InvitationError):
            invitations.create(actor=self.hq, email="x@example.test", role="hq")
        invitation, _ = invitations.create(actor=self.admin, email="y@example.test", role="hq")
        self.assertEqual(invitation.role, "hq")

    def test_expired_revoked_and_resent_links_stop_working(self):
        invitation, token = invitations.create(actor=self.hq, email="z@example.test", role="merchant")
        invitation.expires_at = timezone.now() - timezone.timedelta(minutes=1)
        invitation.save()
        self.assertEqual(self.client.get(reverse("invite_accept", args=[token])).status_code, 410)
        new_token = invitations.reissue(invitation, actor=self.hq)
        self.assertEqual(self.client.get(reverse("invite_accept", args=[new_token])).status_code, 200)
        self.assertEqual(self.client.get(reverse("invite_accept", args=[token])).status_code, 410)
        invitations.revoke(invitation, actor=self.hq)
        self.assertEqual(self.client.get(reverse("invite_accept", args=[new_token])).status_code, 410)

    def test_duplicate_account_email_is_refused(self):
        make_user("existing", "merchant", email="taken@example.test")
        with self.assertRaises(invitations.InvitationError):
            invitations.create(actor=self.hq, email="TAKEN@example.test", role="merchant")

    def test_invitation_from_since_suspended_inviter_does_not_work(self):
        invitation, token = invitations.create(actor=self.hq, email="w@example.test", role="merchant")
        self.hq.is_active = False
        self.hq.save()
        with self.assertRaises(invitations.InvitationError):
            invitations.accept(token, username="w-user", password="Brand-New-Pass-77")


class SecurityCentreTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("sc-admin", "sc@example.test", PASSWORD)
        assign_role(self.admin, "hq")
        self.hq = make_user("sc-hq", "hq")
        self.other_hq = make_user("sc-hq2", "hq")
        self.merchant = make_user("sc-merchant", "merchant")

    def test_merchant_cannot_open(self):
        self.client.force_login(self.merchant)
        self.assertEqual(self.client.get(reverse("hq_security")).status_code, 403)

    def test_actions_need_recent_confirmation(self):
        self.client.force_login(self.hq)
        response = self.client.post(reverse("hq_security"), {"action": "sign_out", "user_id": self.merchant.pk})
        self.assertTrue(response["Location"].startswith(reverse("reauthenticate")))

    def test_suspend_signs_the_person_out_and_is_audited(self):
        other = self.client_class()
        other.force_login(self.merchant)
        self.assertEqual(other.get(reverse("merchant_dashboard")).status_code, 200)
        self.client.force_login(self.hq)
        fresh(self.client)
        self.client.post(reverse("hq_security"), {"action": "suspend", "user_id": self.merchant.pk, "reason": "Left the company"})
        self.merchant.refresh_from_db()
        self.assertFalse(self.merchant.is_active)
        self.assertEqual(other.get(reverse("merchant_dashboard")).status_code, 302)
        log = AuditLog.objects.get(action="user_suspended")
        self.assertEqual(log.reason, "Left the company")

    def test_plain_hq_cannot_touch_other_hq_or_reset_mfa(self):
        enrol(self.merchant)
        self.client.force_login(self.hq)
        fresh(self.client)
        self.client.post(reverse("hq_security"), {"action": "suspend", "user_id": self.other_hq.pk, "reason": "Testing escalation"})
        self.other_hq.refresh_from_db()
        self.assertTrue(self.other_hq.is_active)
        self.client.post(reverse("hq_security"), {"action": "reset_mfa", "user_id": self.merchant.pk, "reason": "Lost phone here"})
        self.assertTrue(mfa.has_mfa(self.merchant))

    def test_security_admin_resets_mfa_with_reason(self):
        enrol(self.merchant)
        self.client.force_login(self.admin)
        fresh(self.client)
        self.client.post(reverse("hq_security"), {"action": "reset_mfa", "user_id": self.merchant.pk, "reason": "Lost phone, verified by call"})
        self.assertFalse(mfa.has_mfa(self.merchant))
        self.assertTrue(AuditLog.objects.filter(action="mfa_reset", object_id=str(self.merchant.pk)).exists())

    def test_page_never_shows_secrets(self):
        _, secret, codes = enrol(self.merchant)
        self.client.force_login(self.admin)
        for tab in ("people", "invitations", "activity", "audit"):
            html = self.client.get(reverse("hq_security") + f"?tab={tab}").content.decode()
            self.assertNotIn(secret, html)
            self.assertNotIn(codes[0], html)


class PeoplePermissionTests(TestCase):
    def test_plain_hq_cannot_create_hq_or_edit_superuser(self):
        admin = User.objects.create_superuser("pp-admin", "pp@example.test", PASSWORD)
        hq = make_user("pp-hq", "hq")
        self.client.force_login(hq)
        self.client.post(reverse("hq_users"), {"full_name": "Escalate", "username": "escalate", "email": "", "role": "hq",
                                               "password": PASSWORD, "is_active": "on"})
        self.assertFalse(User.objects.filter(username="escalate").exists())
        response = self.client.post(reverse("hq_user_edit", args=[admin.pk]), {"username": "pp-admin", "email": "", "role": "merchant",
                                                                               "password": "Hijack-Pass-2026", "is_active": "on"})
        self.assertEqual(response.status_code, 302)
        admin.refresh_from_db()
        self.assertTrue(admin.check_password(PASSWORD))

    def test_role_change_signs_the_person_out(self):
        hq = make_user("pp-hq2", "hq")
        merchant = make_user("pp-merchant", "merchant")
        other = self.client_class()
        other.force_login(merchant)
        self.client.force_login(hq)
        self.client.post(reverse("hq_user_edit", args=[merchant.pk]), {"username": "pp-merchant", "email": "", "role": "underwriter", "is_active": "on"})
        self.assertEqual(other.get(reverse("merchant_dashboard")).status_code, 302)


class MFAKeyConfigurationTests(TestCase):
    """A malformed MFA_ENCRYPTION_KEYS must never turn sign-in into an error page."""

    def test_setup_works_when_the_configured_key_is_not_a_fernet_key(self):
        from django.contrib.auth import get_user_model
        from django.test import override_settings
        from django.urls import reverse

        from accounts import mfa
        from accounts.utils import assign_role

        user = get_user_model().objects.create_user(username="uw-badkey", password="test-pass-123")
        assign_role(user, "underwriter")
        with override_settings(MFA_ENCRYPTION_KEYS="not-a-real-fernet-key"):
            token = mfa.encrypt_secret("JBSWY3DPEHPK3PXP")
            self.assertEqual(mfa.decrypt_secret(token), "JBSWY3DPEHPK3PXP")
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse("mfa_setup")).status_code, 200)

    def test_codes_set_up_before_a_key_was_configured_still_decrypt(self):
        from django.test import override_settings

        from accounts import mfa

        with override_settings(MFA_ENCRYPTION_KEYS=""):
            old = mfa.encrypt_secret("JBSWY3DPEHPK3PXP")
        with override_settings(MFA_ENCRYPTION_KEYS="not-a-real-fernet-key"):
            self.assertEqual(mfa.decrypt_secret(old), "JBSWY3DPEHPK3PXP")
