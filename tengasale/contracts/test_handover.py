"""Handover readiness comes from verified state; connected mode ignores merchant taps."""

from decimal import Decimal

from django.test import override_settings
from django.urls import reverse

from applications.models import DeviceIdentifierReservation
from commissions.models import Commission
from contracts.handover import readiness
from contracts.models import Contract
from contracts.tests import ContractFlowTests

IMEI = "123456789012347"  # Luhn-valid synthetic


class _Base(ContractFlowTests):
    """Reuse the existing contract fixture; skip its own tests here."""

    def _contract(self):
        contract = Contract.from_application(self.app)[0]
        contract.imei_number = IMEI
        contract.customer_terms_accepted = True
        contract.customer_contract_signature = "sig.png"
        contract.warranty_checked = True
        contract.status = Contract.STATUS_WARRANTY_CHECKED
        contract.save()
        self.app.imei_number = IMEI
        self.app.save(update_fields=["imei_number"])
        DeviceIdentifierReservation.objects.create(identifier=IMEI, application=self.app)
        return contract


for _name in [n for n in dir(ContractFlowTests) if n.startswith("test_")]:
    setattr(_Base, _name, None)


@override_settings(TENGA_OPERATING_MODE="demo", UPYA_ENABLED=False, ENABLE_UPYA=False)
class DemoHandoverTests(_Base):
    def test_names_the_next_missing_check(self):
        c = self._contract()
        r = readiness(c)
        self.assertFalse(r.ready)
        self.assertEqual(r.next_check.key, "lock")
        self.assertTrue(r.demo)

    def test_demo_simulation_reaches_ready_once(self):
        c = self._contract()
        url = reverse("contract_progress", args=[c.id])
        self.client.post(url, {"action": "locked"})
        self.client.post(url, {"action": "deposit"})
        self.client.post(url, {"action": "deposit"})  # stale page / double tap
        c.refresh_from_db()
        self.assertEqual(c.status, Contract.STATUS_COMPLETE)
        self.assertTrue(readiness(c).ready)
        self.assertEqual(Commission.objects.filter(application=self.app, role=Commission.ROLE_MERCHANT).count(), 1)

    def test_page_shows_checklist_and_demo_label(self):
        c = self._contract()
        r = self.client.get(reverse("contract_progress", args=[c.id]))
        self.assertContains(r, 'data-testid="handover-checklist"')
        self.assertContains(r, "Demo · no real payment")
        self.assertContains(r, "Simulate device lock (demo)")


@override_settings(TENGA_OPERATING_MODE="connected", UPYA_ENABLED=True, ENABLE_UPYA=True)
class ConnectedHandoverTests(_Base):
    def test_merchant_taps_are_not_evidence(self):
        c = self._contract()
        url = reverse("contract_progress", args=[c.id])
        self.client.post(url, {"action": "locked"})
        self.client.post(url, {"action": "deposit"})
        c.refresh_from_db()
        self.assertFalse(c.phone_locked)
        self.assertFalse(c.deposit_paid)
        self.assertNotEqual(c.status, Contract.STATUS_COMPLETE)
        r = readiness(c)
        self.assertFalse(r.ready)
        self.assertIn("entitlement", [k.key for k in r.checks])

    def test_page_hides_manual_buttons(self):
        c = self._contract()
        r = self.client.get(reverse("contract_progress", args=[c.id]))
        self.assertNotContains(r, "Simulate deposit")
        self.assertNotContains(r, "Simulate device lock")
        self.assertNotContains(r, "Mark Paid Manually")
        self.assertContains(r, "Check status")

    def test_unbound_phone_is_not_ready(self):
        c = self._contract()
        DeviceIdentifierReservation.objects.all().delete()
        self.app.imei_verified = False
        self.app.save(update_fields=["imei_verified"])
        r = readiness(c)
        self.assertFalse([k for k in r.checks if k.key == "device"][0].done)
