"""
Upya sync, webhook, analytics and access-control tests.

A FakeUpya transport stands in for https://data.upya.io/api/v1 and follows the
documented contract (POST /<collection>/search with page/perPage, answering
{"data": [...], "paging": {"page", "perPage", "total", "pages"}}). No network.
"""
import base64
import json
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.test import Client, override_settings
from django.utils import timezone

from accounts.utils import assign_role
from upya_sync import analytics, services
from upya_sync.client import UpyaAuthError, UpyaManageClient, UpyaUnavailable
from upya_sync.models import UpyaAsset, UpyaContract, UpyaPayment, UpyaSyncRun, UpyaWebhookDelivery

pytestmark = pytest.mark.django_db

UPYA = dict(UPYA_MANAGE_BASE_URL="https://data.upya.io", UPYA_MANAGE_USERNAME="api-user", UPYA_MANAGE_PASSWORD="api-pass")


class Resp:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self._body = body if body is not None else {}
        self.headers = headers or {"X-Request-Id": "req-1"}

    @property
    def ok(self):
        return 200 <= self.status_code < 300

    def json(self):
        return self._body


class FakeUpya:
    """Minimal stand-in for the documented Upya v1 search API."""

    def __init__(self, data=None, fail=None):
        self.data = data or {"contracts": [], "assets": [], "payments": []}
        self.fail = fail or {}
        self.calls = []

    def request(self, method, url, auth=None, timeout=None, headers=None, json=None, **kw):
        path = url.split("/api/v1", 1)[1]
        self.calls.append((method, path, json))
        assert auth == (b"api-user", b"api-pass")
        assert timeout is not None
        if method == "GET" and path.startswith("/contracts/"):
            number = path.rsplit("/", 1)[1]
            match = [c for c in self.data["contracts"] if c["contractNumber"] == number]
            return Resp(200, match[0]) if match else Resp(404, {"error": {"code": "NOT_FOUND"}})
        assert method == "POST" and path.endswith("/search"), f"non-read call {method} {path}"
        collection = path.strip("/").split("/")[0]
        queue = self.fail.get(collection)
        if queue:
            status = queue.pop(0)
            return Resp(status, {"error": {"code": "INTERNAL", "message": "x"}})
        rows = self.data.get(collection, [])
        q = (json or {}).get("query") or {}
        if "contractNumber" in q:
            rows = [r for r in rows if r.get("contractNumber") == q["contractNumber"]]
        per, page = json["perPage"], json["page"]
        pages = max(1, -(-len(rows) // per))
        return Resp(200, {"data": rows[(page - 1) * per: page * per],
                          "paging": {"page": page, "perPage": per, "total": len(rows), "pages": pages}})


def contract(n, status="ENABLED", total=1955000, paid=384760, debt=None, product="Samsung A17 (4+128)", **extra):
    c = {
        "_id": f"id{n}", "contractNumber": f"A{n:08d}", "type": "PAYG", "status": status, "ccy": "MWK",
        "client": {"clientNumber": f"C{n}", "profile": {"firstName": "Shamim", "lastName": f"H{n}"}, "contact": {"mobile": "0990422556"}},
        "asset": {"serialNumber": f"35411242261{n:04d}", "paygNumber": f"P{n}"},
        "product": {"name": product, "manufacturer": "Samsung"},
        "totalCost": total, "totalPaid": paid, "remainingDebt": total - paid if debt is None else debt,
        "unUsedBalance": 734,
        "pricingSchedule": {"upfrontPayment": 251160, "upfrontDays": 7, "recurrentPayment": 128580, "minPayment": 4286, "freq": 30},
        "loanSchedule": {"costOfGoods": 850000, "duration": 12},
        "signingDate": "2026-10-24T00:00:00.000Z", "nextStatusUpdate": "2026-12-07T12:52:00.000Z",
        "updatedAt": "2026-12-05T09:01:00.000Z",
    }
    c.update(extra)
    return c


def payment(i, contract_number, amount=4000, status="ACCEPTED", date=None):
    return {"_id": f"pay{i}", "contractNumber": contract_number, "amount": amount, "ccy": "MWK", "status": status,
            "transactionId": f"TX{i}", "date": date or timezone.now().isoformat(), "days": 1, "operator": "Airtel"}


def client_for(fake):
    return UpyaManageClient(session=fake, sleep=lambda s: None)


# ── client safety ─────────────────────────────────────────────────────────────

@override_settings(**UPYA)
def test_client_refuses_write_collections_and_unknown_paths():
    c = client_for(FakeUpya())
    for bad in ("communication", "contracts/A1/pay-off", "users"):
        with pytest.raises(ValueError):
            c.search_page(bad)
    with pytest.raises(ValueError):
        c.get("payments", "X")
    assert not any(hasattr(c, m) for m in ("pay_off", "write_off", "add_payment", "send_bonus", "post", "patch"))


@override_settings(UPYA_MANAGE_USERNAME="", UPYA_MANAGE_PASSWORD="")
def test_client_without_credentials_does_not_call_network():
    fake = FakeUpya()
    from upya_sync.client import UpyaNotConfigured
    with pytest.raises(UpyaNotConfigured):
        client_for(fake).search_page("contracts")
    assert fake.calls == []


@override_settings(**UPYA)
def test_client_retries_rate_limits_then_succeeds():
    fake = FakeUpya({"contracts": [contract(1)]}, fail={"contracts": [429, 503]})
    page = client_for(fake).search_page("contracts")
    assert len(page.data) == 1 and len(fake.calls) == 3


@override_settings(**UPYA)
def test_client_gives_up_cleanly_and_maps_auth_errors():
    fake = FakeUpya(fail={"contracts": [500] * 10})
    with pytest.raises(UpyaUnavailable):
        client_for(fake).search_page("contracts")

    class Denied(FakeUpya):
        def request(self, *a, **k):
            return Resp(401, {"error": {"code": "AUTHENTICATION"}})
    with pytest.raises(UpyaAuthError) as exc:
        client_for(Denied()).search_page("contracts")
    assert "api-pass" not in str(exc.value)


# ── sync ─────────────────────────────────────────────────────────────────────

@override_settings(**UPYA)
def test_full_sync_walks_every_page_and_copies_upya_figures_verbatim():
    contracts = [contract(i) for i in range(1, 8)]
    fake = FakeUpya({"contracts": contracts, "assets": [{"serialNumber": "354112422613419", "status": "DEPLOYED", "purchasePrice": 850000,
                                                         "contract": {"contractNumber": "A00000001"}}],
                     "payments": [payment(i, "A00000001") for i in range(5)]})
    run = services.run_sync(full=True, client=client_for(fake), per_page=3)

    assert run.status == UpyaSyncRun.STATUS_SUCCESS
    assert UpyaContract.objects.count() == 7  # 3 pages of contracts, none skipped
    assert [c[2]["page"] for c in fake.calls if c[1] == "/contracts/search"] == [1, 2, 3]
    c = UpyaContract.objects.get(contract_number="A00000001")
    assert (c.total_cost, c.total_paid, c.remaining_debt) == (Decimal("1955000"), Decimal("384760"), Decimal("1570240"))
    assert c.min_payment == Decimal("4286") and c.unused_balance == Decimal("734") and c.serial_number == "354112422610001"
    assert UpyaPayment.objects.filter(contract=c).count() == 5
    assert UpyaAsset.objects.get().purchase_price == Decimal("850000")


@override_settings(**UPYA)
def test_repeated_sync_is_idempotent_and_reflects_upya_changes():
    fake = FakeUpya({"contracts": [contract(1)], "assets": [], "payments": [payment(1, "A00000001")]})
    services.run_sync(full=True, client=client_for(fake))
    services.run_sync(full=True, client=client_for(fake))
    assert UpyaContract.objects.count() == 1 and UpyaPayment.objects.count() == 1

    fake.data["contracts"] = [contract(1, paid=388760)]
    fake.data["payments"].append(payment(2, "A00000001"))
    fake.data["payments"][0]["status"] = "REVERSED"
    services.run_sync(full=True, client=client_for(fake))
    assert UpyaContract.objects.get().total_paid == Decimal("388760")
    assert UpyaPayment.objects.count() == 2
    assert UpyaPayment.objects.get(transaction_id="TX1").status == "REVERSED"


@override_settings(**UPYA)
def test_incremental_sync_filters_by_update_time_with_overlap():
    fake = FakeUpya({"contracts": [contract(1)], "assets": [], "payments": []})
    first = services.run_sync(client=client_for(fake))
    assert first.mode == UpyaSyncRun.MODE_FULL  # nothing synced before
    fake.calls.clear()
    second = services.run_sync(client=client_for(fake))
    assert second.mode == UpyaSyncRun.MODE_INCREMENTAL
    q = {path: body["query"] for _, path, body in fake.calls}
    assert "$gte" in q["/contracts/search"]["updatedAt"]
    assert "$gte" in q["/payments/search"]["date"]  # payments use a long look-back to catch reversals


@override_settings(**UPYA)
def test_one_failing_collection_keeps_the_others_and_reports_honestly():
    fake = FakeUpya({"contracts": [contract(1)], "assets": [], "payments": []}, fail={"payments": [500] * 10})
    run = services.run_sync(full=True, client=client_for(fake))
    assert run.status == UpyaSyncRun.STATUS_PARTIAL
    assert UpyaContract.objects.count() == 1
    assert any("payments" in e for e in run.errors)
    assert services.freshness()["last_failed"] is True


@override_settings(**UPYA)
def test_concurrent_sync_is_refused_but_abandoned_runs_are_closed():
    UpyaSyncRun.objects.create(mode="full", status="running")
    with pytest.raises(services.SyncAlreadyRunning):
        services.run_sync(client=client_for(FakeUpya()))
    UpyaSyncRun.objects.update(started_at=timezone.now() - timedelta(hours=2))
    run = services.run_sync(client=client_for(FakeUpya()))
    assert run.status == "success"
    assert UpyaSyncRun.objects.filter(status="failed", errors__icontains="Abandoned").exists()


# ── analytics: Upya figures only, nothing invented ───────────────────────────

def _seed(rows):
    for r in rows:
        services.upsert_contract(r)
    UpyaContract.objects.update(review="real")


def test_portfolio_metrics_reconcile_exactly_with_upya_fields():
    _seed([contract(1, paid=400000), contract(2, status="LOCKED", paid=300000), contract(3, status="PAIDOFF", paid=1955000, debt=0)])
    today = timezone.now()
    for i, (amt, st, when) in enumerate([(4000, "ACCEPTED", today), (4500, "REVERSED", today), (9000, "ACCEPTED", today - timedelta(days=40))]):
        services.upsert_payment(payment(i, "A00000001", amt, st, when.isoformat()))

    p = analytics.build_portfolio(now=today)
    m = p.metrics
    assert m["collected_total"].value == Decimal("2655000")
    assert m["outstanding"].value == Decimal("1555000") + Decimal("1655000")  # open contracts only
    assert m["today"].value == Decimal("4000")  # reversed payment excluded
    assert (m["active"].value, m["locked"].value, m["completed"].value) == (1, 1, 1)
    assert m["par"].value == (Decimal("1655000") * 100 / Decimal("3210000")).quantize(Decimal("0.1"))
    assert m["par"].source == "derived" and m["collected_total"].source == "upya"
    assert [c.contract_number for c in p.attention][0] == "A00000002"


def test_forecast_is_capped_by_what_customers_still_owe():
    _seed([contract(1, paid=1950000)])  # owes 5,000; min payment 4,286/day
    assert analytics.expected_collections(7) == Decimal("5000")
    assert analytics.expected_collections(1) == Decimal("4286")


def test_empty_portfolio_states_limitations_instead_of_numbers():
    p = analytics.build_portfolio()
    assert p.metrics["collected_total"].value == 0
    assert "No Upya data has been synchronised yet." in p.limitations


# ── webhook ──────────────────────────────────────────────────────────────────

WEBHOOK = "/integrations/upya/webhook/"


def _event(delivery="d1", number="A00000001", action="PAYMENT"):
    return [{"eventType": "ContractEvent", "type": action, "deliveryId": delivery,
             "contract": {"contractNumber": number, "totalPaid": 999999999}}]


@override_settings(UPYA_WEBHOOK_API_KEY="", UPYA_WEBHOOK_BASIC_USER="")
def test_webhook_refuses_when_no_secret_is_configured():
    r = Client().post(WEBHOOK, data=json.dumps(_event()), content_type="application/json")
    assert r.status_code == 503
    assert not UpyaWebhookDelivery.objects.exists()


@override_settings(UPYA_WEBHOOK_API_KEY="k-123", UPYA_WEBHOOK_API_KEY_HEADER="api-key")
@pytest.mark.parametrize("headers", [{}, {"HTTP_API_KEY": "wrong"}, {"HTTP_AUTHORIZATION": "Basic " + base64.b64encode(b"a:b").decode()}])
def test_webhook_rejects_unauthenticated_calls(headers):
    r = Client().post(WEBHOOK, data=json.dumps(_event()), content_type="application/json", **headers)
    assert r.status_code == 401
    assert not UpyaWebhookDelivery.objects.exists()


@override_settings(UPYA_WEBHOOK_API_KEY="k-123", **UPYA)
def test_webhook_refreshes_from_upya_and_never_trusts_pushed_figures():
    fake = FakeUpya({"contracts": [contract(1, paid=388760)], "payments": [payment(1, "A00000001")]})
    with patch("upya_sync.services.UpyaManageClient", lambda: client_for(fake)):
        r = Client().post(WEBHOOK, data=json.dumps(_event()), content_type="application/json", HTTP_API_KEY="k-123")
        again = Client().post(WEBHOOK, data=json.dumps(_event()), content_type="application/json", HTTP_API_KEY="k-123")

    assert r.json() == {"status": "Success"} and again.json() == {"status": "Success"}
    assert UpyaContract.objects.get().total_paid == Decimal("388760")  # Upya's read API, not the push
    assert UpyaWebhookDelivery.objects.count() == 1  # duplicate delivery acknowledged, not reprocessed
    assert UpyaWebhookDelivery.objects.get().outcome == "refreshed"
    assert sum(1 for c in fake.calls if c[0] == "GET") == 1


@override_settings(UPYA_WEBHOOK_API_KEY="k-123")
def test_webhook_test_delivery_is_acknowledged():
    r = Client().post(WEBHOOK, data=json.dumps({"test": True}), content_type="application/json", HTTP_API_KEY="k-123")
    assert r.json() == {"status": "Success"}


# ── access control ──────────────────────────────────────────────────────────

def _user(role):
    u = get_user_model().objects.create_user(username=f"u-{role}", password="pass-12345")
    assign_role(u, role)
    return u


@pytest.mark.parametrize("url", ["/hq/integrations/upya/", "/hq/portfolio/upya/"])
def test_hq_pages_are_hidden_from_non_hq_roles(url):
    for role in ("merchant", "underwriter"):
        c = Client()
        c.force_login(_user(role))
        assert c.get(url).status_code in (302, 403)
    assert Client().get(url).status_code in (302, 403)


@override_settings(**UPYA)
def test_hq_health_page_shows_state_without_secrets():
    c = Client()
    c.force_login(_user("hq"))
    body = c.get("/hq/integrations/upya/").content.decode()
    assert 'data-testid="upya-health"' in body and "api-pass" not in body and "api-user" not in body


@override_settings(**UPYA)
def test_manual_refresh_requires_post_and_hq():
    c = Client()
    c.force_login(_user("merchant"))
    assert c.post("/hq/integrations/upya/refresh/").status_code in (302, 403)
    assert not UpyaSyncRun.objects.exists()
    hq = Client()
    hq.force_login(_user("hq"))
    assert hq.get("/hq/integrations/upya/refresh/").status_code == 405
    with patch("upya_sync.views.start_sync") as run:
        run.return_value = UpyaSyncRun.objects.create(mode="incremental", status="running")
        r = hq.post("/hq/integrations/upya/refresh/")
    assert r.status_code == 302 and run.called


def test_empty_portfolio_page_shows_no_invented_numbers():
    """Before any sync, the page must say there is no data, not show MWK 0."""
    c = Client()
    c.force_login(_user("hq"))
    body = c.get("/hq/portfolio/upya/").content.decode()
    assert 'data-testid="portfolio-empty"' in body
    assert 'data-testid="collected-today"' not in body
    assert "MWK 0" not in body
