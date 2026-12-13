from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from accounts.forms import HQUserForm
from accounts.utils import assign_role
from core.models import AuditLog


class HQUserConflictTests(TestCase):
    def setUp(self):
        self.User = get_user_model()
        self.hq = self.User.objects.create_superuser(username="hq-conflict-test", password="test-pass-123")
        assign_role(self.hq, "hq")
        self.client.force_login(self.hq)

    def payload(self, username):
        return {
            "username": username,
            "email": "user@example.com",
            "full_name": "Test User",
            "password": "new-test-pass-123",
            "role": "underwriter",
            "is_active": "on",
        }

    def test_duplicate_submission_preserves_existing_account(self):
        url = reverse("hq_users")
        data = self.payload("duplicate-user")
        first = self.client.post(url, data)
        existing = self.User.objects.get(username="duplicate-user")
        # Success redirect carries the created user so the list can highlight it.
        self.assertRedirects(first, f"{url}?created={existing.pk}", fetch_redirect_response=False)
        data["role"] = "hq"
        data["password"] = "different-test-pass"
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 200)
        self.assertIn("username", response.context["form"].errors)
        existing.refresh_from_db()
        self.assertEqual(existing.profile.role, "underwriter")
        self.assertTrue(existing.check_password("new-test-pass-123"))
        self.assertEqual(self.User.objects.filter(username="duplicate-user").count(), 1)
        self.assertEqual(AuditLog.objects.filter(action="hq_user_create", object_id=str(existing.pk)).count(), 1)

    def test_create_conflict_after_validation_returns_form_error(self):
        original_is_valid = HQUserForm.is_valid
        def validate_then_insert(form):
            valid = original_is_valid(form)
            if valid:
                self.User.objects.create_user(username="racing-user", password="existing-test-pass")
            return valid

        with patch.object(HQUserForm, "is_valid", validate_then_insert):
            response = self.client.post(reverse("hq_users"), self.payload("racing-user"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("already exists", str(response.context["form"].errors["username"]))
        existing = self.User.objects.get(username="racing-user")
        self.assertTrue(existing.check_password("existing-test-pass"))
        self.assertFalse(AuditLog.objects.filter(action="hq_user_create", object_id=str(existing.pk)).exists())

    def test_edit_conflict_after_validation_preserves_original_user(self):
        original = self.User.objects.create_user(username="original-user", password="original-test-pass")
        assign_role(original, "merchant")
        original_is_valid = HQUserForm.is_valid
        def validate_then_insert(form):
            valid = original_is_valid(form)
            if valid:
                self.User.objects.create_user(username="racing-edit", password="existing-test-pass")
            return valid

        with patch.object(HQUserForm, "is_valid", validate_then_insert):
            response = self.client.post(reverse("hq_user_edit", args=[original.pk]), self.payload("racing-edit"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("already exists", str(response.context["form"].errors["username"]))
        original.refresh_from_db()
        self.assertEqual(original.username, "original-user")
        self.assertEqual(original.profile.role, "merchant")
        self.assertTrue(original.check_password("original-test-pass"))
