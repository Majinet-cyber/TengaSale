"""Tenga contracts tied to Upya: right payload, same money, live read-back, finished only on Upya's word.

Synthetic records only; Upya is an in-memory stand-in and no request leaves the machine.
"""
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from applications.models import FinancingApplication
from contracts.handover import readiness
from contracts.models import Contract
from contracts.test_handover import IMEI, _Base
from deals.models import DeviceBrand, DeviceDeal
from upya_sync import linking, outbox
from upya_sync.client import Page, UpyaUnavailable
from upya_sync.models import UpyaAsset, UpyaContract, UpyaDeal, UpyaOutboxItem
from upya_sync.test_outbox import CONNECTED_WRITES, FakeUpya

LOGIN = dict(UPYA_MANAGE_USERNAME="qa@example.invalid", UPYA_MANAGE_PASSWORD="synthetic")


class ReadOnlyUpya:
    """Answers the three reads linking makes."""

    def __init__(self, contract, unit=None, down=False):
        self.contract, self.unit, self.down = contract, unit, down

    def get(self, collection, number):
        if self.down:
            raise UpyaUnavailable("Upya did not respond in time.")
        return self.contract if number == self.contract["contractNumber"] else {}

    def iter_search(self, collection, query=None, **kw):
        yield Page(data=[], page=1, pages=1, total=0)

    def search_page(self, collection, query=None, **kw):
        data = [self.unit] if self.unit else []
        return Page(data=data, page=1, pages=1, total=len(data))


class PayloadTests(TestCase):
    def app(self, **kw):
        values = {"customer_name": "Thoko Grace Phiri", "customer_phone": "991000001", **kw}
        return FinancingApplication(pk=7, **values)

    def test_phone_uses_the_documented_fields(self):
        p = outbox._client_payload(self.app(gender="female"))
        self.assertEqual(p["contact"], {"countryCode": "+265", "mobile": "991000001"})
        self.assertEqual(p["profile"], {"firstName": "Thoko", "lastName": "Grace Phiri", "gender": "Female"})

    def test_every_local_way_of_writing_a_number_is_the_same(self):
        for number in ("991000001", "0991000001", "+265991000001", "265 991 000 001"):
            self.assertEqual(outbox._mobile(self.app(customer_phone=number)), "991000001", number)
        self.assertEqual(outbox._mobile(self.app(customer_phone="12345")), "")

    def test_incomplete_customer_is_named(self):
        self.assertIn("last name", outbox._client_problem(outbox._client_payload(self.app(customer_name="Thoko"))))
        self.assertIn("phone", outbox._client_problem(outbox._client_payload(self.app(customer_phone=""))))


class TermsTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user("link_m", password="x")
        self.offer = DeviceDeal.objects.create(brand=DeviceBrand.objects.create(name="TECNO"), model_name="POP 20", specs="4+128",
                                               cash_price=Decimal("340000"), upya_deal_number="DL-SYN-1")
        self.app = FinancingApplication.objects.create(
            created_by=user, status="approved", review_status="approved", deal=self.offer, customer_name="Thoko Phiri",
            customer_phone="991000001", calculated_total_loan=Decimal("850000"), calculated_deposit_amount=Decimal("110500"),
            selected_cash_price=Decimal("340000"), calculated_daily_payment=Decimal("2330"), calculated_monthly_payment=Decimal("70800"))
        self.deal = UpyaDeal.objects.create(deal_number="DL-SYN-1", name="Pop 20", status="Active",
                                            total_cost=Decimal("850000"), upfront=Decimal("110500"))

    def test_same_money_may_be_sent(self):
        self.assertEqual(linking.terms_problem(self.app), "")

    def test_different_money_is_held_and_named(self):
        UpyaDeal.objects.update(total_cost=Decimal("900000"))
        with override_settings(**CONNECTED_WRITES):
            fake = FakeUpya()
            outbox.enqueue_onboarding(self.app)
            for _ in range(3):
                UpyaOutboxItem.objects.update(next_attempt_at=self.app.created_at)
                outbox.process_due(writer=fake)
        item = UpyaOutboxItem.objects.get(operation="create_contract")
        self.assertEqual((item.status, fake.creates["contract"]), ("held", 0))
        self.assertIn("900,000 in Upya", item.last_error)

    def test_unread_or_closed_deal_is_not_used(self):
        UpyaDeal.objects.update(status="Archived")
        self.assertIn("not active", linking.terms_problem(self.app))
        UpyaDeal.objects.all().delete()
        self.assertIn("not been read", linking.terms_problem(self.app))

    @override_settings(**CONNECTED_WRITES)
    def test_work_left_by_a_stopped_server_is_picked_up_once(self):
        fake = FakeUpya()
        outbox.enqueue_onboarding(self.app)
        UpyaOutboxItem.objects.filter(operation="create_client").update(
            status="in_flight", updated_at=timezone.now() - timedelta(minutes=30))
        outbox.process_due(writer=fake)
        outbox.process_due(writer=fake)
        self.assertEqual(fake.creates, {"client": 1, "contract": 1})  # the contract does not wait for another round

    def test_newest_deal_version_is_kept(self):
        class Deals:
            def iter_search(self, *a, **k):
                yield Page(data=[{"dealNumber": "D1", "dealVersion": 2, "totalCost": 20, "pricingSchedule": {"upfront": 3}},
                                 {"dealNumber": "D1", "dealVersion": 1, "totalCost": 10}], page=1, pages=1, total=2)
        self.assertEqual(linking.refresh_deals(Deals()), 1)
        d = UpyaDeal.objects.get(deal_number="D1")
        self.assertEqual((d.version, d.total_cost, d.upfront), (2, Decimal("20"), Decimal("3")))

    def test_an_existing_upya_contract_is_linked_only_by_the_same_phone(self):
        UpyaContract.objects.create(contract_number="A12345678", serial_number="1" * 15, client_number="C4759813")
        self.assertFalse(linking.link_existing(self.app, "A12345678"))
        self.app.imei_number = "1" * 15
        self.app.save(update_fields=["imei_number"])
        self.assertEqual(linking.unlinked_approvals()[0]["match"].contract_number, "A12345678")
        self.assertTrue(linking.link_existing(self.app, "A12345678"))
        self.app.refresh_from_db()
        self.assertEqual((self.app.upya_contract_number, self.app.upya_client_number), ("A12345678", "C4759813"))


@override_settings(TENGA_OPERATING_MODE="connected", UPYA_ENABLED=True, ENABLE_UPYA=True, **LOGIN)
class LiveContractTests(_Base):
    def setUp(self):
        super().setUp()
        self.c = self._contract()
        self.app.upya_contract_number = "A12345678"
        self.app.save(update_fields=["upya_contract_number"])
        self.remote = {"contractNumber": "A12345678", "status": "LOCKED", "totalPaid": 0, "totalCost": 1000,
                       "paygNumber": "PG-SYN-1", "pricingSchedule": {"upfrontPayment": 100}}
        self.unit = {"serialNumber": IMEI, "status": "DEPLOYED", "lockable": True,
                     "nextLockingDate": "2027-01-10T00:00:00Z", "contract": {"contractNumber": "A12345678"}}

    def read(self, **kw):
        return linking.refresh_application(self.app, client=ReadOnlyUpya({**self.remote, **kw}, self.unit), force=True)

    def test_nothing_finishes_before_upya_has_the_deposit(self):
        self.assertEqual(self.read(), "")
        done = {c.key: c.done for c in readiness(self.c).checks}
        self.assertTrue(done["lock"])
        self.assertFalse(done["deposit"])
        self.assertFalse(linking.complete_if_ready(self.app))

    def test_upya_deposit_and_enabled_phone_finish_it_once(self):
        self.read(status="ENABLED", totalPaid=100)
        self.assertTrue(readiness(self.c).ready)
        self.assertTrue(linking.complete_if_ready(self.app))
        self.assertFalse(linking.complete_if_ready(self.app))
        self.c.refresh_from_db()
        self.assertEqual(self.c.status, Contract.STATUS_COMPLETE)

    def test_a_unit_on_another_contract_proves_nothing(self):
        self.unit["contract"] = {"contractNumber": "A99999999"}
        self.read(status="ENABLED", totalPaid=100)
        done = {c.key: c.done for c in readiness(self.c).checks}
        self.assertFalse(done["entitlement"])
        self.assertFalse(done["lock"])
        self.assertEqual(UpyaAsset.objects.get().contract_number, "A99999999")

    def test_a_lockable_phone_type_alone_is_not_device_control(self):
        del self.unit["nextLockingDate"]
        self.read(status="ENABLED", totalPaid=100)
        self.assertFalse(linking.complete_if_ready(self.app))

    def test_outage_is_reported_and_changes_nothing(self):
        reason = linking.refresh_application(self.app, client=ReadOnlyUpya(self.remote, down=True), force=True)
        self.assertIn("did not respond", reason)
        self.assertFalse(UpyaContract.objects.exists())

    def test_check_button_replaces_the_manual_taps(self):
        html = self.client.get(reverse("contract_progress", args=[self.c.id])).content.decode()
        self.assertIn('value="check_upya"', html)
        self.assertNotIn('value="deposit"', html)


class HQPagesTests(TestCase):
    def setUp(self):
        admin = get_user_model().objects.create_superuser("link-admin", "l@example.invalid", "test-pass-123")
        self.client.force_login(admin)
        session = self.client.session
        session["tenga_mfa_ok"] = True
        session.save()

    def test_pages_say_what_is_missing(self):
        r = self.client.get(reverse("upya_outbox"))
        self.assertContains(r, "Not sending")
        self.assertContains(r, "Upya accepts Tenga&#x27;s login")
        self.assertContains(self.client.get(reverse("upya_phone_links")), "has not accepted")

    def test_only_a_deal_read_from_upya_can_be_matched(self):
        offer = DeviceDeal.objects.create(brand=DeviceBrand.objects.create(name="itel"), model_name="A1", specs="2+32",
                                          cash_price=Decimal("100000"))
        for number, expected in (("MADE-UP", ""), ("D-OK", "D-OK")):
            UpyaDeal.objects.get_or_create(deal_number="D-OK")
            self.client.post(reverse("upya_phone_links"), {"do": "save", "offer_id": offer.pk, "deal_number": number})
            offer.refresh_from_db()
            self.assertEqual(offer.upya_deal_number, expected)

    def test_rows_say_whether_the_money_agrees(self):
        from core.commercial import contract_total_from_cash, deposit_from_total

        offer = DeviceDeal.objects.create(brand=DeviceBrand.objects.create(name="itel"), model_name="A1", specs="2+32",
                                          cash_price=Decimal("100000"), upya_deal_number="D-1")
        total = contract_total_from_cash(offer.cash_price, offer.loan_multiplier)
        deal = UpyaDeal.objects.create(deal_number="D-1", name="itel A1", total_cost=total,
                                       upfront=deposit_from_total(total, offer.deposit_percent))
        self.assertContains(self.client.get(reverse("upya_phone_links")), "Same total and deposit as Upya")
        deal.total_cost += 5000
        deal.save()
        self.assertContains(self.client.get(reverse("upya_phone_links")), "Differs: total MWK")
