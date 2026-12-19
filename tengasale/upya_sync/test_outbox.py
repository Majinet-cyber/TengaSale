"""Upya onboarding outbox: one remote client, one remote contract, no blind retries."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from applications.models import FinancingApplication
from deals.models import DeviceBrand, DeviceDeal
from upya_sync import outbox
from upya_sync.client import UpyaUnavailable
from upya_sync.models import UpyaDeal, UpyaOfferDeal, UpyaOutboxItem

CONNECTED_WRITES = dict(TENGA_OPERATING_MODE="connected", UPYA_ENABLED=True, ENABLE_UPYA=True,
                        UPYA_WRITES_ENABLED=True)


class FakeUpya:
    """In-memory stand-in for the documented endpoints. No network."""

    def __init__(self):
        self.clients, self.contracts = {}, {}
        self.creates = {"client": 0, "contract": 0}
        self.timeout_after_create = set()   # simulate: remote succeeded, we saw a timeout
        self.down = False

    def find_client_by_external_id(self, ext):
        if self.down:
            raise UpyaUnavailable("Upya did not respond in time.")
        return next((n for n, c in self.clients.items() if c["externalId"] == ext), "")

    def create_client(self, payload):
        assert "clientNumber" not in payload  # Upya issues client numbers
        self.creates["client"] += 1
        num = f"C{200000000 + len(self.clients) + 1}"   # synthetic, Upya format
        self.clients[num] = payload
        if "client" in self.timeout_after_create:
            self.timeout_after_create.discard("client")
            raise UpyaUnavailable("Upya did not respond in time.")
        return num

    def find_contract_by_external_id(self, ext):
        for num, c in self.contracts.items():
            if c["externalId"] == ext:
                return num
        return ""

    def create_contract(self, payload):
        self.creates["contract"] += 1
        num = f"A{10000000 + len(self.contracts) + 1}"   # synthetic, Upya format
        self.contracts[num] = payload
        if "contract" in self.timeout_after_create:
            self.timeout_after_create.discard("contract")
            raise UpyaUnavailable("Upya did not respond in time.")
        return num


def ready_deal(offer, total, deposit, *, term=12, number="DL-SYN-1"):
    """A deal already created in Upya, read back and checked."""
    offer.upya_product_reference = offer.upya_product_reference or "P-SYN"
    offer.save()
    UpyaDeal.objects.update_or_create(deal_number=number, defaults={
        "name": "Synthetic", "status": "Active", "total_cost": total, "upfront": deposit, "version": 1})
    return UpyaOfferDeal.objects.create(offer=offer, term_months=term, pricing_version=offer.pricing_version,
                                        product_reference=offer.upya_product_reference, total=total, deposit=deposit, recurring=1,
                                        every_days=30, status="verified", deal_number=number, deal_version=1)


class OutboxTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user("ob_m", password="x")
        brand = DeviceBrand.objects.create(name="TECNO")
        self.deal = DeviceDeal.objects.create(brand=brand, model_name="POP 20", specs="4+128",
                                              cash_price=Decimal("340000"))
        self.app = FinancingApplication.objects.create(
            created_by=user, status="approved", deal=self.deal,
            customer_name="Thoko Phiri", customer_phone="991000001",
        )
        # The matched Upya deal charges exactly what this application was quoted.
        from core.commercial import pricing_from_application

        pricing = pricing_from_application(self.app)
        ready_deal(self.deal, pricing["contract_total"], pricing["deposit_required"], term=self.app.term_months or 12)
        self.fake = FakeUpya()

    def run_all(self, rounds=4):
        for _ in range(rounds):
            UpyaOutboxItem.objects.update(next_attempt_at=self.app.created_at)  # make all due
            outbox.process_due(writer=self.fake)

    @override_settings(**CONNECTED_WRITES)
    def test_enqueue_is_idempotent(self):
        outbox.enqueue_onboarding(self.app)
        outbox.enqueue_onboarding(self.app)
        self.assertEqual(UpyaOutboxItem.objects.count(), 2)

    @override_settings(TENGA_OPERATING_MODE="demo", UPYA_ENABLED=False, ENABLE_UPYA=False)
    def test_demo_records_never_enqueued(self):
        self.assertEqual(outbox.enqueue_onboarding(self.app), 0)
        self.assertFalse(UpyaOutboxItem.objects.exists())

    @override_settings(**CONNECTED_WRITES)
    def test_happy_path_one_client_one_contract(self):
        outbox.enqueue_onboarding(self.app)
        self.run_all()
        self.assertEqual(self.fake.creates, {"client": 1, "contract": 1})
        self.assertEqual(set(UpyaOutboxItem.objects.values_list("status", flat=True)), {"succeeded"})

    @override_settings(**CONNECTED_WRITES)
    def test_timeout_after_remote_success_does_not_create_twice(self):
        self.fake.timeout_after_create = {"client", "contract"}
        outbox.enqueue_onboarding(self.app)
        self.run_all(rounds=6)
        self.assertEqual(self.fake.creates, {"client": 1, "contract": 1})
        contract_item = UpyaOutboxItem.objects.get(operation="create_contract")
        self.assertEqual(contract_item.status, "succeeded")
        self.assertEqual(contract_item.remote_ref, "A10000001")
        self.app.refresh_from_db()
        self.assertEqual(self.app.upya_contract_number, "A10000001")
        self.assertEqual(self.app.upya_client_number, "C200000001")

    @override_settings(**CONNECTED_WRITES)
    def test_unmapped_deal_is_held_not_guessed(self):
        UpyaOfferDeal.objects.all().delete()
        outbox.enqueue_onboarding(self.app)
        self.run_all()
        item = UpyaOutboxItem.objects.get(operation="create_contract")
        self.assertEqual(item.status, "held")
        self.assertEqual(self.fake.creates["contract"], 0)

    @override_settings(TENGA_OPERATING_MODE="connected", UPYA_ENABLED=True, ENABLE_UPYA=True,
                       UPYA_WRITES_ENABLED=False)
    def test_writes_disabled_by_default_hold_everything(self):
        outbox.enqueue_onboarding(self.app)
        self.run_all()
        self.assertEqual(self.fake.creates, {"client": 0, "contract": 0})
        self.assertEqual(set(UpyaOutboxItem.objects.values_list("status", flat=True)), {"held"})

    @override_settings(**CONNECTED_WRITES)
    def test_outage_backs_off_then_needs_reconcile(self):
        self.fake.down = True
        outbox.enqueue_onboarding(self.app)
        self.run_all(rounds=outbox.MAX_ATTEMPTS + 1)
        item = UpyaOutboxItem.objects.get(operation="create_client")
        self.assertEqual(item.status, "needs_reconcile")
        self.assertNotIn("991000001", item.last_error)

    @override_settings(**CONNECTED_WRITES)
    def test_payload_has_no_kyc_or_internal_fields(self):
        payload = outbox._client_payload(self.app)
        flat = str(payload)
        for banned in ("national_id", "kyc", "manager_comment", "risk", "imei"):
            self.assertNotIn(banned, flat.lower())

    def test_writer_refuses_when_writes_disabled(self):
        from upya_sync.client import UpyaNotConfigured
        from upya_sync.writer import UpyaOnboardingWriter

        with self.assertRaises(UpyaNotConfigured):
            UpyaOnboardingWriter().create_client({"clientNumber": "TG-X"})


class UpyaNumberTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user("num_m", password="x")
        self.app = FinancingApplication.objects.create(created_by=user, status="approved")
        from applications.test_helpers import attach_complete_pricing

        attach_complete_pricing(self.app)

    @override_settings(**CONNECTED_WRITES)
    def test_unexpected_number_goes_to_reconcile(self):
        class Odd(FakeUpya):
            def create_client(self, payload):
                self.creates["client"] += 1
                return "TS-MW-123"
        fake = Odd()
        outbox.enqueue_onboarding(self.app)
        UpyaOutboxItem.objects.update(next_attempt_at=self.app.created_at)
        outbox.process_due(writer=fake)
        self.assertEqual(UpyaOutboxItem.objects.get(operation="create_client").status, "needs_reconcile")
        self.app.refresh_from_db()
        self.assertEqual(self.app.upya_client_number, "")

    @override_settings(TENGA_OPERATING_MODE="connected", UPYA_ENABLED=True, ENABLE_UPYA=True)
    def test_connected_display_shows_only_upya_numbers(self):
        from contracts.models import Contract

        c = Contract.from_application(self.app)[0]
        self.assertEqual(c.display_number, "")          # no Tenga-made number shown
        self.app.upya_contract_number = "A12345678"
        self.app.save(update_fields=["upya_contract_number"])
        c.refresh_from_db()
        self.assertEqual(c.display_number, "A12345678")

    @override_settings(TENGA_OPERATING_MODE="demo", UPYA_ENABLED=False, ENABLE_UPYA=False)
    def test_demo_keeps_local_number(self):
        from contracts.models import Contract

        c = Contract.from_application(self.app)[0]
        self.assertEqual(c.display_number, c.contract_number)
