"""Visible versions and safe updates: one version source, a no-store endpoint that
reports only the serving build, idempotent release notes and a release command."""
import json
import shutil
import tempfile
from io import StringIO
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.utils import assign_role
from core import release
from core.models import AppVersion, AppVersionSeen


class ReleaseSourceTests(TestCase):
    def setUp(self):
        release.current.cache_clear()
        self.addCleanup(release.current.cache_clear)

    def test_repository_release_files_are_consistent(self):
        self.assertEqual(release.validate(), [])
        self.assertEqual(settings.APP_VERSION, release.read_version())

    def test_build_id_prefers_render_commit_and_is_stable(self):
        env = {"RENDER_GIT_COMMIT": "105741fa6f2c4b7318de2ad4f1ba86057174a62d"}
        self.assertEqual(release.compute_build_id(env), "105741fa6f2c")
        self.assertEqual(release.compute_build_id(env), release.compute_build_id(dict(env)))

    def test_local_fallback_is_deterministic_without_git(self):
        with mock.patch.object(release, "_git_head", return_value=""):
            first, second = release.compute_build_id({}), release.compute_build_id({})
        self.assertEqual(first, second)
        self.assertTrue(first.startswith("local-"))

    def test_validate_catches_reuse_order_and_missing_notes(self):
        rows = [{"version": "1.2.0", "date": "2027-01-01", "notes": ["a"]},
                {"version": "1.2.0", "date": "2026-12-01", "notes": ["b"]},
                {"version": "1.3.0", "date": "2026-11-01", "notes": []}]
        problems = " ".join(release.validate("1.2.0", rows))
        self.assertIn("listed twice", problems)
        self.assertIn("strictly decreasing", problems)
        self.assertIn("1 to 3", problems)
        self.assertIn("newest entry", " ".join(release.validate("9.9.9", rows[:1])))


class AppVersionEndpointTests(TestCase):
    def setUp(self):
        release.current.cache_clear()
        self.addCleanup(release.current.cache_clear)

    def test_endpoint_reports_serving_build_and_is_never_cached(self):
        with mock.patch.dict("os.environ", {"TENGA_BUILD_ID": "buildaaaa1111"}):
            release.current.cache_clear()
            response = self.client.get(reverse("app_version"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        data = response.json()
        self.assertEqual(set(data), {"version", "build", "date", "notes", "has_notes"})
        self.assertEqual(data["build"], "buildaaaa111")
        self.assertEqual(data["version"], release.read_version())
        self.assertLessEqual(len(data["notes"]), 3)

    def test_admin_edits_never_advertise_an_update(self):
        before = self.client.get(reverse("app_version")).json()
        AppVersion.objects.create(version="99.0.0", title="Typed in admin", notes="x", is_active=True)
        after = self.client.get(reverse("app_version")).json()
        self.assertEqual(before, after)

    def test_endpoint_is_read_only(self):
        self.assertEqual(self.client.post(reverse("app_version")).status_code, 405)


class AppVersionBroadcastTests(TestCase):
    def test_active_release_broadcasts_once_even_when_notes_are_edited(self):
        with mock.patch("notifications.models.Notification.broadcast") as broadcast:
            record = AppVersion.objects.create(version="1.1.0-test", title="t", notes="first", is_active=True)
            record.notes = "edited"
            record.save()
            record.save()
            self.assertEqual(broadcast.call_count, 1)

    def test_mirroring_the_serving_release_is_idempotent_and_silent(self):
        with mock.patch("notifications.models.Notification.broadcast") as broadcast:
            first = release.ensure_release_record()
            second = release.ensure_release_record()
        self.assertEqual(first.pk, second.pk)
        self.assertFalse(broadcast.called)


class VersionVisibilityTests(TestCase):
    def setUp(self):
        self.version = release.read_version()

    def login(self, role):
        user = get_user_model().objects.create_user("ver-" + role, password="Synthetic-Pass-2026!")
        assign_role(user, role)
        self.client.force_login(user)
        return user

    def test_hq_shows_version_in_rail_more_and_menu_and_embeds_build(self):
        self.login("hq")
        html = self.client.get(reverse("hq_dashboard")).content.decode()
        self.assertIn(f'Tenga v{self.version}</a>', html)
        self.assertIn('data-testid="more-version"', html)
        self.assertIn('meta name="tenga-build"', html)
        self.assertIn("tenga-update.js", html)
        self.assertIn("data-tenga-update-open hidden", html)

    def test_merchant_sees_version_and_update_pill_slot(self):
        self.login("merchant")
        html = self.client.get(reverse("merchant_dashboard")).content.decode()
        self.assertIn('meta name="tenga-build"', html)
        self.assertIn("data-tenga-update-open", html)

    def test_sign_in_shows_version_linking_to_about(self):
        html = self.client.get(reverse("login")).content.decode()
        self.assertIn(f'href="{reverse("about_tenga")}" data-testid="version-label">Tenga v{self.version}', html)

    def test_landing_page_stays_quiet(self):
        html = self.client.get("/").content.decode()
        self.assertNotIn("tenga-update.js", html)

    def test_about_lists_history_build_and_records_notes_read(self):
        user = self.login("hq")
        response = self.client.get(reverse("about_tenga"))
        self.assertContains(response, "Release history")
        self.assertContains(response, 'data-testid="about-build"')
        self.assertContains(response, "Check for updates")
        self.client.post(reverse("release_notes_seen"))
        self.assertTrue(AppVersionSeen.objects.filter(user=user, version__version=self.version).exists())

    def test_about_hides_release_history_from_non_hq(self):
        self.login("underwriter")
        response = self.client.get(reverse("about_tenga"))
        self.assertNotContains(response, "Release history")
        self.assertContains(response, 'data-testid="about-build"')

    def test_public_about_works_signed_out(self):
        self.assertContains(self.client.get(reverse("about_tenga")), f"Tenga v{self.version}")


class ReleaseCommandTests(TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "VERSION").write_text("1.1.0\n", encoding="utf-8")
        (self.tmp / "releases.json").write_text(json.dumps({"releases": [{"version": "1.1.0", "date": "2026-12-12", "notes": ["First"]}]}), encoding="utf-8")
        self.addCleanup(release.current.cache_clear)

    def run_cmd(self, *args):
        out = StringIO()
        with override_settings(BASE_DIR=self.tmp):
            call_command("release", *args, stdout=out)
        return out.getvalue()

    def test_default_is_a_patch_proposal_that_writes_nothing(self):
        out = self.run_cmd("--notes", "Fixed a typo")
        self.assertIn("Next (patch): 1.1.1", out)
        self.assertEqual((self.tmp / "VERSION").read_text().strip(), "1.1.0")

    def test_yes_records_version_date_and_notes(self):
        self.run_cmd("--minor", "--notes", "New thing", "--date", "2027-01-05", "--yes")
        self.assertEqual((self.tmp / "VERSION").read_text().strip(), "1.2.0")
        top = json.loads((self.tmp / "releases.json").read_text())["releases"][0]
        self.assertEqual(top, {"version": "1.2.0", "date": "2027-01-05", "notes": ["New thing"]})
        self.assertIn("Release files OK: Tenga v1.2.0", self.run_cmd("--check"))

    def test_rejects_missing_or_too_many_notes(self):
        with self.assertRaises(CommandError):
            self.run_cmd("--yes")
        with self.assertRaises(CommandError):
            self.run_cmd("--notes", "a", "--notes", "b", "--notes", "c", "--notes", "d", "--yes")

    def test_check_flags_a_reused_number(self):
        (self.tmp / "releases.json").write_text(json.dumps({"releases": [
            {"version": "1.1.0", "date": "2026-12-12", "notes": ["x"]},
            {"version": "1.1.0", "date": "2026-12-01", "notes": ["y"]}]}), encoding="utf-8")
        with self.assertRaises(CommandError):
            self.run_cmd("--check")


class ServiceWorkerScopeTests(TestCase):
    def test_worker_caches_only_static_and_cleans_only_its_own_caches(self):
        sw = (Path(settings.BASE_DIR) / "static/sw.js").read_text(encoding="utf-8")
        self.assertIn('url.pathname.startsWith("/static/")', sw)
        self.assertNotIn('request.destination === "image" ||', sw)
        self.assertIn('key.startsWith("tengasale-")', sw)
        self.assertIn('"/api/"', sw)


class ReleaseNotesVisibilityTests(TestCase):
    """Release notes are internal; ordinary users only learn a version exists."""

    def _user(self, username, role):
        from django.contrib.auth import get_user_model

        from accounts.models import UserProfile

        user = get_user_model().objects.create_user(username=username, password="x-Synthetic-1")
        profile, _ = UserProfile.objects.get_or_create(user=user)
        profile.role = role
        profile.save()
        return user

    def test_merchant_and_anonymous_get_no_notes(self):
        from unittest import mock

        payload = {"version": "9.9.9", "build": "b", "date": "2026-12-18", "notes": ["internal detail"], "has_notes": True}
        with mock.patch("core.release.public_payload", return_value=payload):
            anon = self.client.get(reverse("app_version")).json()
            self.client.force_login(self._user("m_notes", "merchant"))
            merchant = self.client.get(reverse("app_version")).json()
        for data in (anon, merchant):
            self.assertEqual(data["notes"], [])
            self.assertFalse(data["has_notes"])
            self.assertEqual(data["version"], "9.9.9")

    def test_hq_gets_notes(self):
        from unittest import mock

        payload = {"version": "9.9.9", "build": "b", "date": "2026-12-18", "notes": ["internal detail"], "has_notes": True}
        self.client.force_login(self._user("hq_notes", "hq"))
        with mock.patch("core.release.public_payload", return_value=payload):
            data = self.client.get(reverse("app_version")).json()
        self.assertEqual(data["notes"], ["internal detail"])
