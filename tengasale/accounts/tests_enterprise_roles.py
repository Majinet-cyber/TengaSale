"""Enterprise roles: server-side page access, read-only roles, limits, delegation and switching."""
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts import roles
from accounts.models import RoleAssignment, StaffRole
from accounts.utils import assign_role, role_redirect_url
from core.models import AuditLog


def role(name):
    return StaffRole.objects.get(name=name)


class RoleTestCase(TestCase):
    def setUp(self):
        cache.clear()
        if not StaffRole.objects.filter(name="Accountant").exists():
            roles.seed_catalogue()
        self.User = get_user_model()
        self.admin = self.User.objects.create_superuser("sec-admin", "sec@example.invalid", "test-pass-123")

    def staff(self, username, *role_names, **assignment):
        user = self.User.objects.create_user(username=username, password="test-pass-123")
        assign_role(user, "hq")
        for name in role_names:
            RoleAssignment.objects.create(user=user, staff_role=role(name), granted_by=self.admin, **assignment)
        return user


class PermissionMatrixTests(RoleTestCase):
    # (role, pages it must open, pages it must not open)
    MATRIX = [
        ("Accountant", ["hq_payment_collections", "hq_reconciliation"], ["hq_beam", "hq_security", "hq_users", "hq_products"]),
        ("Collections Officer", ["hq_payment_collections", "hq_portfolio"], ["hq_reconciliation", "hq_security", "hq_beam"]),
        ("Investor", ["hq_portfolio_investor_report"], ["hq_portfolio", "hq_dashboard", "hq_beam", "hq_applications", "hq_users"]),
        ("Board Member", ["hq_beam", "hq_portfolio"], ["hq_users", "hq_security", "hq_payment_collections"]),
        ("Underwriting Manager", ["hq_underwriter_queue", "hq_applications"], ["hq_payment_collections", "hq_security"]),
        ("Chief Technology Officer", ["hq_security", "hq_beam"], ["hq_payment_collections", "hq_portfolio"]),
        ("Inventory Manager", ["hq_products", "hq_devices"], ["hq_portfolio", "hq_users", "hq_beam"]),
        ("Internal Auditor", ["hq_audit_trail", "hq_reconciliation"], ["hq_products", "hq_beam"]),
    ]

    def test_each_role_opens_only_its_pages(self):
        for name, allowed, refused in self.MATRIX:
            user = self.staff(f"m-{name[:10].lower().replace(' ', '-')}", name)
            self.client.force_login(user)
            for page in allowed:
                status = self.client.get(reverse(page)).status_code
                self.assertNotEqual(status, 403, f"{name} should open {page}")
            for page in refused:
                self.assertEqual(self.client.get(reverse(page)).status_code, 403, f"{name} must not open {page}")

    def test_a_typed_address_is_refused_not_just_hidden(self):
        self.client.force_login(self.staff("acct-typed", "Accountant"))
        response = self.client.get(reverse("hq_security"))
        self.assertEqual(response.status_code, 403)
        self.assertContains(response, "Your role does not include this page.", status_code=403)

    def test_menu_hides_what_the_role_cannot_open(self):
        self.client.force_login(self.staff("acct-menu", "Accountant"))
        html = self.client.get(reverse("hq_payment_collections")).content.decode()
        self.assertNotIn('data-testid="rail-settings"', html)
        self.assertNotIn('data-testid="rail-integrations"', html)
        self.assertIn('data-testid="rail-finance"', html)

    def test_unmapped_hq_pages_are_refused_for_role_holders(self):
        self.assertEqual(roles.modules_for_route("hq_some_new_page_nobody_mapped"), "deny")
        user = self.staff("acct-unmapped", "Accountant")
        self.assertFalse(roles.may_open_hq_route(user, "hq_some_new_page_nobody_mapped"))


class NoLockoutTests(RoleTestCase):
    def test_hq_accounts_without_a_job_role_keep_full_access(self):
        legacy = self.User.objects.create_user(username="legacy-hq", password="test-pass-123")
        assign_role(legacy, "hq")
        self.client.force_login(legacy)
        for page in ("hq_security", "hq_beam", "hq_portfolio", "hq_payment_collections"):
            self.assertNotEqual(self.client.get(reverse(page)).status_code, 403, page)

    def test_superusers_keep_everything(self):
        self.client.force_login(self.admin)
        for page in ("hq_security", "hq_beam", "hq_role_assignments"):
            self.assertNotEqual(self.client.get(reverse(page)).status_code, 403, page)


class ReadOnlyTests(RoleTestCase):
    def test_view_only_roles_cannot_change_anything(self):
        auditor = self.staff("auditor", "Internal Auditor")
        self.client.force_login(auditor)
        self.assertNotEqual(self.client.get(reverse("hq_reconciliation")).status_code, 403)
        response = self.client.post(reverse("hq_reconciliation"), {"anything": "1"})
        self.assertEqual(response.status_code, 403)
        self.assertContains(response, "can view HQ but not change anything", status_code=403)

    def test_a_view_only_role_plus_a_working_role_can_work(self):
        both = self.staff("auditor-acct", "Internal Auditor", "Accountant")
        self.assertFalse(roles.is_read_only(both))


class DelegationAndSwitchingTests(RoleTestCase):
    def test_a_delegation_ends_by_itself(self):
        user = self.staff("delegate", "Accountant", ends_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(roles.active_assignments(user), [])
        self.client.force_login(user)
        # Expired delegation: back to a legacy HQ account with no job role, nothing granted by the role remains.
        self.assertFalse(roles.has_job_roles(user))

    def test_switching_to_one_role_narrows_access_to_that_role(self):
        user = self.staff("switcher", "Accountant", "Inventory Manager")
        self.client.force_login(user)
        self.assertNotEqual(self.client.get(reverse("hq_products")).status_code, 403)
        accountant = user.role_assignments.get(staff_role__name="Accountant")
        self.client.post(reverse("role_switch"), {"assignment": accountant.pk})
        self.assertEqual(self.client.get(reverse("hq_products")).status_code, 403)
        self.client.post(reverse("role_switch"), {"assignment": ""})
        self.assertNotEqual(self.client.get(reverse("hq_products")).status_code, 403)

    def test_cannot_switch_to_someone_elses_role(self):
        mine = self.staff("me-switch", "Accountant")
        theirs = self.staff("them-switch", "Inventory Manager").role_assignments.get()
        self.client.force_login(mine)
        self.client.post(reverse("role_switch"), {"assignment": theirs.pk})
        self.assertIsNone(self.client.session.get("active_role_assignment"))

    def test_people_land_in_their_workspace(self):
        self.assertEqual(role_redirect_url(self.staff("land-inv", "Investor")), reverse("hq_portfolio_investor_report"))
        self.assertEqual(role_redirect_url(self.staff("land-acct", "Accountant")), reverse("hq_payment_collections"))


class ApprovalLimitTests(RoleTestCase):
    def test_limit_is_the_smallest_across_roles(self):
        user = self.staff("limited", "Underwriter", approval_limit=Decimal("300000"))
        RoleAssignment.objects.create(user=user, staff_role=role("Underwriting Manager"), approval_limit=Decimal("800000"))
        self.assertEqual(roles.approval_limit(user), Decimal("300000"))
        self.assertTrue(roles.within_approval_limit(user, 300000))
        self.assertFalse(roles.within_approval_limit(user, 300001))

    def test_the_approval_guard_refuses_above_the_limit(self):
        from applications.models import FinancingApplication
        from risk.services import can_approve_application

        user = self.staff("limited-guard", "Underwriter", approval_limit=Decimal("100000"))
        merchant = self.User.objects.create_user(username="limit-merchant", password="test-pass-123")
        assign_role(merchant, "merchant")
        app = FinancingApplication.objects.create(
            created_by=merchant, status="under_review", customer_name="Synthetic Limit", calculated_total_loan=Decimal("250000"))
        result = can_approve_application(app, requesting_user=user)
        self.assertFalse(result["can_approve"])
        self.assertIn("above your approval limit", result["blocked_reason"])


class GrantingTests(RoleTestCase):
    def grant(self, actor, person, name, **extra):
        self.client.force_login(actor)
        import time

        from accounts import mfa

        session = self.client.session
        session[mfa.FRESH_AUTH_KEY] = int(time.time())
        session.save()
        data = {"action": "grant", "user": person.pk, "staff_role": role(name).pk, "reason": "Synthetic test grant", **extra}
        return self.client.post(reverse("hq_role_assignments"), data)

    def test_only_security_admins_grant_and_never_to_themselves(self):
        person = self.User.objects.create_user(username="new-accountant", password="test-pass-123")
        hq_staff = self.staff("plain-hq-granter")  # HQ, no job role, not a superuser
        self.grant(hq_staff, person, "Accountant")
        self.assertFalse(RoleAssignment.objects.filter(user=person).exists())
        self.grant(self.admin, self.admin, "Investor")
        self.assertFalse(RoleAssignment.objects.filter(user=self.admin).exists())

    def test_a_grant_is_recorded_and_can_be_removed(self):
        person = self.User.objects.create_user(username="new-acct-2", password="test-pass-123")
        self.grant(self.admin, person, "Accountant", district="Lilongwe", approval_limit="500000")
        a = RoleAssignment.objects.get(user=person)
        self.assertEqual(a.district, "Lilongwe")
        self.assertEqual(a.approval_limit, Decimal("500000"))
        self.assertTrue(AuditLog.objects.filter(action="role_granted", object_id=str(a.pk)).exists())
        self.client.post(reverse("hq_role_assignments"), {"action": "revoke", "assignment": a.pk, "reason": "Synthetic test"})
        a.refresh_from_db()
        self.assertIsNotNone(a.revoked_at)
        self.assertEqual(roles.active_assignments(person), [])
        self.assertTrue(AuditLog.objects.filter(action="role_revoked", object_id=str(a.pk)).exists())


class RouteCoverageTests(TestCase):
    def test_every_hq_page_needs_a_named_module(self):
        """A new HQ page must be given a module in accounts.roles.ROUTE_MODULES, or role holders are refused it."""
        from django.urls import get_resolver
        from django.urls.resolvers import URLResolver

        def walk(patterns, prefix="", ns=()):
            for p in patterns:
                if isinstance(p, URLResolver):
                    yield from walk(p.url_patterns, prefix + str(p.pattern), ns + ((p.namespace,) if p.namespace else ()))
                else:
                    yield "/" + prefix + str(p.pattern), ":".join(ns + (p.name or "",)), ns

        unmapped = []
        for path, view_name, ns in walk(get_resolver().url_patterns):
            name = view_name.split(":")[-1]
            if set(ns) & roles.SELF_GUARDED_NAMESPACES or not (name.startswith("hq_") or "/hq/" in path):
                continue
            if roles.modules_for_route(f"{view_name} {path}") == "deny":
                unmapped.append(view_name)
        self.assertEqual(unmapped, [])
