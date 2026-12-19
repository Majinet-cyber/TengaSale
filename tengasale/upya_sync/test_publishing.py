"""One fixed-price Upya deal per phone and plan: created once, read back, used only when the money agrees.

Synthetic records only; Upya is an in-memory stand-in.
"""
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from deals.models import DeviceBrand, DeviceDeal
from deals.quote import quote_for_deal
from upya_sync import publishing
from upya_sync.client import UpyaError, UpyaUnavailable
from upya_sync.models import UpyaDeal, UpyaOfferDeal, UpyaRecord

pytestmark = pytest.mark.django_db


class FakeDeals:
    def __init__(self):
        self.saved, self.creates, self.lose_answer, self.refuse, self.change = {}, 0, False, False, {}

    def find(self, name):
        return [d for d in self.saved.values() if d["dealName"] == name]

    def read(self, number):
        return self.saved.get(number, {})

    def create(self, p):
        if self.refuse:
            raise UpyaError("Upya refused the request.", status=400)
        self.creates += 1
        number = f"X{self.creates:04d}"
        s = p["pricingSchedule"]
        self.saved[number] = {
            "dealNumber": number, "dealName": p["dealName"], "dealVersion": 1, "type": p["type"], "status": "Active", "ccy": p["ccy"],
            "totalCost": p["totalCost"], "eligibleProduct": {"productReference": p["productReference"], "name": "Phone"},
            "pricingSchedule": {"upfront": s["upfrontPayment"], "upfrontDays": s["upfrontDays"], "recurring": s["recurrentPayment"],
                                "days": s["freq"], "minPayment": s["minPayment"]}, **self.change}
        if self.lose_answer:
            self.lose_answer = False
            raise UpyaUnavailable("Upya did not respond in time.")
        return number


@pytest.fixture
def offer(settings):
    settings.UPYA_MANAGE_USERNAME, settings.UPYA_MANAGE_PASSWORD, settings.UPYA_DEALS_ENABLED = "qa", "synthetic", True
    UpyaRecord.objects.create(kind="products", number="P-1", name="Pop 20", status="Active")
    UpyaDeal.objects.create(deal_number="RULES", name="12-month", status="Active", raw={"backPay": "On", "noApprovalNeeded": True})
    return DeviceDeal.objects.create(brand=DeviceBrand.objects.create(name="TECNO"), model_name="POP 20", specs="4+128",
                                     cash_price=Decimal("340000"), upya_product_reference="P-1")


def test_created_once_then_checked(offer):
    fake = FakeDeals()
    row = publishing.publish(offer, 12, writer=fake)
    again = publishing.publish(offer, 12, writer=fake)
    assert (row.status, again.pk, fake.creates) == ("verified", row.pk, 1)
    assert publishing.is_ready(offer)
    quote = quote_for_deal(offer, term_months=12)
    sent = publishing._payload(offer, quote)
    assert sent["pricingSchedule"]["recurrentPayment"] == float(quote.installment * 30)  # daily plan, billed every 30 days
    assert sent["backPay"] == "On" and sent["noApprovalNeeded"] is True


def test_a_lost_answer_never_makes_a_second_deal(offer):
    fake = FakeDeals()
    fake.lose_answer = True
    assert publishing.publish(offer, 12, writer=fake).status == "checking"
    assert publishing.publish(offer, 12, writer=fake).status == "verified"
    assert fake.creates == 1


@pytest.mark.parametrize("change,word", [({"totalCost": 1}, "total"), ({"eligibleProduct": {"productReference": "P-2"}}, "phone"),
                                         ({"status": "Archived"}, "archived"), ({"totalCost": None}, "none in Upya")])
def test_a_deal_that_differs_is_not_used(offer, change, word):
    fake = FakeDeals()
    fake.change = change
    row = publishing.publish(offer, 12, writer=fake)
    assert row.status == "different" and word in row.last_error
    assert not publishing.is_ready(offer)


def test_a_refusal_is_shown_and_can_be_retried(offer):
    fake = FakeDeals()
    fake.refuse = True
    assert publishing.publish(offer, 12, writer=fake).status == "failed"
    fake.refuse = False
    assert publishing.publish(offer, 12, writer=fake).status == "verified"


def test_a_new_price_needs_a_new_deal_and_keeps_the_old_one(offer):
    fake = FakeDeals()
    first = publishing.publish(offer, 12, writer=fake)
    offer.cash_price, offer.pricing_version = Decimal("400000"), offer.pricing_version + 1
    offer.save()
    assert not publishing.is_ready(offer)
    second = publishing.publish(offer, 12, writer=fake)
    first.refresh_from_db()
    assert first.deal_number != second.deal_number and first.status == "verified"


def test_nothing_is_created_while_switched_off_or_unmatched(offer, settings):
    fake = FakeDeals()
    settings.UPYA_DEALS_ENABLED = False
    with pytest.raises(ValueError, match="switched off"):
        publishing.publish(offer, 12, writer=fake)
    settings.UPYA_DEALS_ENABLED = True
    offer.upya_product_reference = ""
    with pytest.raises(ValueError, match="Choose the matching"):
        publishing.publish(offer, 12, writer=fake)
    assert fake.creates == 0 and not UpyaOfferDeal.objects.exists()


def test_hq_matches_only_phones_read_from_upya(offer, client):
    client.force_login(get_user_model().objects.create_superuser("pub-admin", "p@example.invalid", "test-pass-123"))
    session = client.session
    session["tenga_mfa_ok"] = True
    session.save()
    url = reverse("upya_phone_links")
    client.post(url, {"do": "phone", "offer_id": offer.pk, "product_reference": "MADE-UP"})
    offer.refresh_from_db()
    assert offer.upya_product_reference == "P-1"
    page = client.get(url).content.decode()
    assert "Create in Upya" in page and "every 30 days" in page
