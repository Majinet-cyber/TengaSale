from importlib import import_module

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from django.core.files.base import ContentFile

from applications.forms import LocationNextOfKinForm
from applications.models import FinancingApplication
from applications.tests import PNG_BYTES
from accounts.utils import assign_role

from .data import DIRECTORY, MALAWI_TAS_BY_REGION
from .models import District, Region, TraditionalAuthority


class GeographySeedTests(TestCase):
    def test_seed_command_creates_regions_districts_and_tas(self):
        call_command("seed_malawi_locations")
        expected = {
            (region, district, name)
            for region, districts in MALAWI_TAS_BY_REGION.items()
            for district, names in districts.items()
            for name in names
        }
        self.assertEqual(len(expected), 301)
        self.assertEqual(sum(len(names) for districts in DIRECTORY.values() for names in districts.values()), 439)
        self.assertEqual(len({district for _, district, _ in expected}), 28)
        self.assertEqual(Region.objects.count(), 3)
        for region, total in (("Central", 10), ("Southern", 15), ("Northern", 7)):
            self.assertEqual(District.objects.filter(region__name=region).count(), total)
        rows = TraditionalAuthority.objects.values_list("district__region__name", "district__name", "name")
        self.assertFalse(expected.difference(rows))
        self.assertFalse(TraditionalAuthority.objects.filter(district__name="Lilongwe City", name="Area 25").exists())
        district = District.objects.get(region__name="Central", name="Lilongwe")
        old = TraditionalAuthority.objects.create(district=district, name="Historical entry")
        count = TraditionalAuthority.objects.count()
        call_command("seed_malawi_locations")
        self.assertEqual(TraditionalAuthority.objects.count(), count)
        self.assertTrue(TraditionalAuthority.objects.filter(pk=old.pk).exists())

    def test_dry_run_and_legacy_names(self):
        from io import StringIO

        region = Region.objects.create(name="Northern Region")
        old = District.objects.create(region=region, name="Mzuzu")
        call_command("seed_malawi_locations", "--dry-run", stdout=StringIO())
        self.assertTrue(District.objects.filter(pk=old.pk, name="Mzuzu").exists())
        self.assertFalse(Region.objects.filter(name="Northern").exists())
        call_command("seed_malawi_locations")
        self.assertTrue(District.objects.filter(pk=old.pk, name="Mzuzu City", region__name="Northern").exists())

    def test_admin_imports_do_not_crash(self):
        admin_module = import_module("geography.admin")

        self.assertIs(admin_module.Region, Region)
        self.assertIn(Region, admin.site._registry)


class LocationGeographyTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="merchant", password="test-pass-123")
        assign_role(self.user, "merchant")
        self.client.login(username="merchant", password="test-pass-123")
        self.app = FinancingApplication.objects.create(
            created_by=self.user,
            customer_phone="990870616",
        )
        self.app.customer_face_image.save("face.png", ContentFile(PNG_BYTES), save=False)
        self.app.id_front_image.save("front.png", ContentFile(PNG_BYTES), save=False)
        self.app.id_back_image.save("back.png", ContentFile(PNG_BYTES), save=False)
        self.app.save()

    def location_data(self, **overrides):
        data = {
            "region": "Central",
            "district": "Lilongwe",
            "traditional_authority": "Chitukula",
            "precise_location": "Area 25",
            "next_of_kin_1_name": "Mary Banda",
            "next_of_kin_1_phone": "991111111",
            "next_of_kin_1_relationship": "Family",
        }
        data.update(overrides)
        return data

    def test_location_page_contains_location_fields_and_ta_json(self):
        response = self.client.get(reverse("location_details", args=[self.app.id]))

        self.assertContains(response, 'name="region"')
        self.assertContains(response, 'name="district"')
        self.assertContains(response, 'name="traditional_authority"')
        self.assertContains(response, "geography-data")
        self.assertContains(response, "Chitukula")
        self.assertContains(response, "Chakhaza")

    def test_cannot_submit_location_without_ta(self):
        response = self.client.post(
            reverse("location_details", args=[self.app.id]),
            self.location_data(traditional_authority=""),
        )

        self.app.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(self.app.status, "location_details")
        self.assertContains(response, "This field is required.")

    def test_valid_location_submission_saves_selected_ta(self):
        response = self.client.post(reverse("location_details", args=[self.app.id]), self.location_data())

        self.app.refresh_from_db()
        self.assertRedirects(response, reverse("work_details", args=[self.app.id]))
        self.assertEqual(self.app.region, "Central")
        self.assertEqual(self.app.district, "Lilongwe")
        self.assertEqual(self.app.traditional_authority, "Chitukula")

    def test_save_exit_validates_and_resumes_with_the_saved_address(self):
        url = reverse("location_details", args=[self.app.id]) + "?save_exit=1"
        self.assertEqual(self.client.post(url, self.location_data(district="Dowa")).status_code, 200)
        self.app.refresh_from_db()
        self.assertFalse(self.app.district)
        response = self.client.post(url, self.location_data())
        self.assertRedirects(response, reverse("merchant_dashboard"), fetch_redirect_response=False)
        self.app.refresh_from_db()
        self.assertEqual(self.app.traditional_authority, "Chitukula")
        self.assertEqual(self.app.status, "location_details")

    def test_district_selection_filters_tas_correctly(self):
        response = self.client.get(reverse("location_details", args=[self.app.id]))
        areas = response.context["geography_data"]["Central"]
        self.assertIn("Chadza", areas["Lilongwe"])
        self.assertIn("Chitukula", areas["Lilongwe"])
        self.assertIn("Chakhaza", areas["Dowa"])
        self.assertNotIn("Chitukula", areas["Dowa"])
        self.assertIn("Area 25", areas["Lilongwe City"])
        self.assertContains(response, "malawi-location.js")

    def test_city_area_and_wrong_parent(self):
        data = self.location_data(district="Lilongwe City", traditional_authority="Area 25")
        form = LocationNextOfKinForm(data, instance=self.app)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertIn("traditional_authority", LocationNextOfKinForm(
            self.location_data(traditional_authority="Area 25")).errors)
        self.assertIn("district", LocationNextOfKinForm(self.location_data(region="Southern")).errors)

    def test_saved_spelling_scoped_to_one_application_and_district(self):
        self.app.region = "Central"
        self.app.district = "Lilongwe"
        self.app.traditional_authority = "Historical entry"
        data = self.location_data(traditional_authority=self.app.traditional_authority)
        form = LocationNextOfKinForm(data, instance=self.app)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertIn("traditional_authority", LocationNextOfKinForm(data).errors)
        self.assertIn("traditional_authority", LocationNextOfKinForm(
            dict(data, district="Dowa"), instance=self.app).errors)
