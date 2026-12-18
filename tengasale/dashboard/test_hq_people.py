"""HQ People: directory first, short Add user form, and all twelve roles survive
creation, editing and sign-in with the right destination. Synthetic accounts only."""
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from accounts.forms import ROLE_ACCESS, ROLE_CHOICES, RECOMMERCE_ROLE_CODES, user_role_code
from accounts.models import Department, StaffRole
from accounts.utils import assign_role, role_redirect_url

User = get_user_model()
PASSWORD = "Synthetic-Pass-2026!"


class HQPeopleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        # HQ-level roles may only be granted by a security administrator (superuser).
        cls.hq = User.objects.create_superuser("people-hq", "people-hq@example.test", PASSWORD)
        assign_role(cls.hq, "hq")
        dept, _ = Department.objects.get_or_create(name="Recommerce", defaults={"slug": "recommerce"})
        for code in RECOMMERCE_ROLE_CODES:
            StaffRole.objects.update_or_create(code=code, defaults={"name": code, "department": dept, "portal_role": "hq", "active": True})

    def setUp(self):
        import time

        from accounts.mfa import FRESH_AUTH_KEY

        self.client.force_login(self.hq)
        session = self.client.session
        session[FRESH_AUTH_KEY] = int(time.time())  # privileged grants need a recent password check
        session.save()

    def create(self, username, role, **extra):
        data = {"full_name": "Synthetic " + username, "username": username, "email": "", "role": role,
                "password": PASSWORD, "is_active": "on", **extra}
        return self.client.post(reverse("hq_users"), data)

    def test_directory_comes_first_and_add_form_opens_only_on_request(self):
        page = self.client.get(reverse("hq_users"))
        self.assertContains(page, 'data-testid="people-search"')
        self.assertContains(page, 'id="add-user" hidden')
        opened = self.client.get(reverse("hq_users") + "?add=1")
        self.assertNotContains(opened, 'id="add-user" hidden')
        self.assertContains(opened, "What this role can open")

    def test_every_role_has_an_access_summary(self):
        self.assertEqual(set(ROLE_ACCESS), {code for code, _ in ROLE_CHOICES})

    def test_all_twelve_roles_create_sign_in_and_keep_their_role(self):
        self.assertEqual(len(ROLE_CHOICES), 12)
        for code, label in ROLE_CHOICES:
            with self.subTest(role=code):
                username = "syn-" + code.replace("_", "-")
                response = self.create(username, code)
                self.assertEqual(response.status_code, 302, getattr(response, "context", None) and response.context["form"].errors)
                user = User.objects.get(username=username)
                self.assertEqual(user_role_code(user), code)
                self.assertTrue(user.check_password(PASSWORD))
                directory = self.client.get(reverse("hq_users"))
                self.assertContains(directory, f'data-testid="people-role-{username}">{label}<')
                # Sign in as them on a separate client and land on their own home.
                other = self.client_class()
                login = other.post(reverse("login"), {"username": username, "password": PASSWORD})
                self.assertEqual(login.status_code, 302)
                self.assertEqual(login["Location"], role_redirect_url(user))

    def test_technician_stays_technician_after_edit(self):
        self.create("syn-tech", "recommerce_technician")
        tech = User.objects.get(username="syn-tech")
        edit = self.client.get(reverse("hq_user_edit", args=[tech.pk]))
        self.assertEqual(edit.context["form"]["role"].value(), "recommerce_technician")
        self.client.post(reverse("hq_user_edit", args=[tech.pk]), {
            "full_name": "Synthetic Tech Renamed", "username": "syn-tech", "email": "", "role": "recommerce_technician",
            "password": "", "is_active": "on"})
        tech.refresh_from_db()
        self.assertEqual(user_role_code(tech), "recommerce_technician")
        self.assertEqual(role_redirect_url(tech), "/tengasale/recommerce/refurbishment/")

    def test_blank_password_on_edit_keeps_the_existing_password(self):
        self.create("syn-keep", "merchant")
        user = User.objects.get(username="syn-keep")
        self.client.post(reverse("hq_user_edit", args=[user.pk]), {
            "full_name": "Synthetic Keep", "username": "syn-keep", "email": "", "role": "merchant", "password": "", "is_active": "on"})
        user.refresh_from_db()
        self.assertTrue(user.check_password(PASSWORD))

    def test_suspended_user_cannot_sign_in(self):
        self.create("syn-off", "merchant")
        user = User.objects.get(username="syn-off")
        self.client.post(reverse("hq_user_edit", args=[user.pk]), {
            "full_name": "Synthetic Off", "username": "syn-off", "email": "", "role": "merchant", "password": ""})
        user.refresh_from_db()
        self.assertFalse(user.is_active)
        other = self.client_class()
        self.assertEqual(other.post(reverse("login"), {"username": "syn-off", "password": PASSWORD}).status_code, 200)

    def test_errors_keep_input_and_never_echo_the_password(self):
        response = self.create("", "merchant")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, PASSWORD)
        self.assertContains(response, 'value="Synthetic "')
        self.assertNotContains(response, 'id="add-user" hidden')

    def test_success_offers_view_user_and_add_another(self):
        response = self.create("syn-next", "underwriter")
        page = self.client.get(response["Location"])
        self.assertContains(page, 'data-testid="people-view-user"')
        self.assertContains(page, 'data-testid="people-add-another"')

    def test_non_hq_cannot_open_people(self):
        merchant = User.objects.create_user("syn-merchant-only", password=PASSWORD)
        assign_role(merchant, "merchant")
        self.client.force_login(merchant)
        self.assertNotEqual(self.client.get(reverse("hq_users")).status_code, 200)
