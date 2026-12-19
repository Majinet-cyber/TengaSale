import base64
import hmac
import json
import logging

from django.conf import settings
from django.contrib import messages
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from accounts.decorators import hq_required
from core.models import AuditLog

from .analytics import build_portfolio, reconcile_with_local
from .client import UpyaError, manage_configured
from .models import UpyaAsset, UpyaContract, UpyaPayment, UpyaSyncRun, UpyaWebhookDelivery
from .services import SyncAlreadyRunning, freshness, refresh_contract, refresh_if_due, start_sync
from .verification import diagnosis, latest_check, rows, run_check

logger = logging.getLogger(__name__)


# ── Webhook ───────────────────────────────────────────────────────────────────

def _webhook_authentic(request) -> bool | None:
    """True/False when a secret is configured; None when none is configured."""
    api_key = str(getattr(settings, "UPYA_WEBHOOK_API_KEY", "") or "")
    header = str(getattr(settings, "UPYA_WEBHOOK_API_KEY_HEADER", "api-key") or "api-key")
    basic_user = str(getattr(settings, "UPYA_WEBHOOK_BASIC_USER", "") or "")
    basic_pass = str(getattr(settings, "UPYA_WEBHOOK_BASIC_PASSWORD", "") or "")
    if not api_key and not (basic_user and basic_pass):
        return None
    if api_key:
        sent = request.headers.get(header, "")
        if sent and hmac.compare_digest(sent.encode(), api_key.encode()):
            return True
    if basic_user and basic_pass:
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Basic "):
            try:
                user, _, password = base64.b64decode(auth[6:]).decode().partition(":")
            except Exception:
                return False
            if hmac.compare_digest(user.encode(), basic_user.encode()) and hmac.compare_digest(password.encode(), basic_pass.encode()):
                return True
    return False


def _contract_number(event: dict) -> str:
    for path in (("contract", "contractNumber"), ("payment", "contractNumber"), ("asset", "contract", "contractNumber")):
        cur = event
        for part in path:
            cur = cur.get(part) if isinstance(cur, dict) else None
        if cur:
            return str(cur)
    return ""


@csrf_exempt
@require_POST
def upya_webhook(request):
    """
    Upya event receiver. Events are TRIGGERS: we re-read the contract from
    Upya's read API rather than trusting figures in the push, so a replayed or
    malformed event can never write money values Upya did not report.
    Answers {"status": "Success"} as Upya expects; duplicates are acknowledged
    without reprocessing (X-Webhook-Delivery-Id).
    """
    authentic = _webhook_authentic(request)
    if authentic is None:
        logger.error("Upya webhook rejected: no webhook secret configured")
        return JsonResponse({"status": "Rejected", "message": "Webhook authentication is not configured."}, status=503)
    if not authentic:
        logger.warning("Upya webhook rejected: authentication failed")
        return JsonResponse({"status": "Rejected"}, status=401)

    try:
        body = json.loads(request.body or b"[]")
    except ValueError:
        return JsonResponse({"status": "Rejected", "message": "Invalid JSON"}, status=400)
    if isinstance(body, dict) and body.get("test"):
        return JsonResponse({"status": "Success"})
    events = body if isinstance(body, list) else [body]

    header_id = request.headers.get("X-Webhook-Delivery-Id", "")
    for index, event in enumerate(e for e in events if isinstance(e, dict)):
        delivery_id = str(event.get("deliveryId") or header_id or "")
        if not delivery_id:
            continue
        if index and not event.get("deliveryId"):
            delivery_id = f"{delivery_id}:{index}"
        contract_number = _contract_number(event)
        try:
            with transaction.atomic():  # savepoint: a duplicate must not poison the request transaction
                delivery = UpyaWebhookDelivery.objects.create(
                    delivery_id=delivery_id[:80],
                    event_type=str(event.get("eventType") or "")[:40],
                    action=str(event.get("type") or "")[:40],
                    contract_number=contract_number[:60],
                    payload=event,
                )
        except IntegrityError:
            continue  # already received: acknowledge, do not reprocess

        outcome, error = "recorded", ""
        if contract_number and manage_configured():
            try:
                outcome = "refreshed" if refresh_contract(contract_number) else "not_found_in_upya"
                if outcome == "refreshed":
                    from .linking import on_upya_change

                    on_upya_change(contract_number)
            except UpyaError as exc:
                outcome, error = "refresh_failed", str(exc)[:255]
            except Exception:
                logger.exception("Upya webhook refresh crashed for %s", contract_number)
                outcome, error = "refresh_failed", "Unexpected error; the next scheduled sync will catch up."
        elif contract_number:
            outcome = "awaiting_sync"
        delivery.outcome, delivery.error, delivery.processed_at = outcome, error, timezone.now()
        delivery.save(update_fields=["outcome", "error", "processed_at"])
    return JsonResponse({"status": "Success"})


# ── HQ: integration health centre ───────────────────────────────────────────

def _areas(check) -> list[dict]:
    """Each kind of record: what Upya says it holds beside what Tenga has copied."""
    copied = {
        "clients": UpyaContract.objects.exclude(client_number="").values("client_number").distinct().count(),
        "contracts": UpyaContract.objects.count(),
        "assets": UpyaAsset.objects.count(),
        "payments": UpyaPayment.objects.count(),
    }
    icons = {"clients": "people", "contracts": "file-earmark-text", "assets": "phone", "payments": "cash-stack"}
    by_key = {r["key"]: r for r in rows(check)}
    out = []
    for key, label in (("clients", "Customers"), ("contracts", "Contracts"), ("assets", "Devices"), ("payments", "Payments")):
        row = by_key.get(key)
        if row is None:
            state, words = "warn", "Not tested"
        elif not row["ok"]:
            state, words = "bad", "Refused" if row["code"] in ("AUTHENTICATION", "PERMISSION") else "No answer"
        elif key != "clients" and row["count"] != copied[key]:
            state, words = "warn", "Counts differ"
        else:
            state, words = "ok", "Readable" if key == "clients" else "Counts match"
        out.append({"label": label, "icon": icons[key], "state": state, "words": words,
                    "upya": row["count"] if row and row["ok"] else None, "copied": copied[key]})
    return out


def _checklist(check, fresh, webhook_secured, discrepancies) -> list[dict]:
    codes = {r["key"]: r for r in rows(check)}
    accepted = any(r["ok"] or r["code"] == "PERMISSION" for r in codes.values())
    return [
        {"done": manage_configured(), "text": "Upya login saved on the server"},
        {"done": accepted, "text": "Upya accepts the login"},
        {"done": bool(check and check.ok), "text": "Contracts, devices and payments can be read"},
        {"done": fresh["last_success"] is not None, "text": "First full copy finished"},
        {"done": fresh["last_success"] is not None and not discrepancies, "text": "Tenga's contracts agree with Upya"},
        {"done": webhook_secured, "text": "Live updates secured with a shared key"},
    ]


@hq_required(sensitive=True)
@require_POST
def test_connection(request):
    check = run_check(trigger="manual", user=request.user)
    AuditLog.objects.create(user=request.user, action="upya_connection_tested", object_type="UpyaConnectionCheck",
                            object_id=str(check.pk), detail={"ok": check.ok})
    verdict = diagnosis(check, freshness())
    (messages.success if check.ok else messages.error)(request, f"{verdict['title']}. {verdict['text']}")
    return redirect("upya_health")


@hq_required
def integration_health(request):
    from portal.models import PaymentContract

    refresh_if_due()
    fresh = freshness()
    recent_runs = UpyaSyncRun.objects.select_related("triggered_by")[:12]
    deliveries = UpyaWebhookDelivery.objects.all()[:10]
    check = latest_check() if manage_configured() else None  # an old answer says nothing about a removed login
    webhook_secured = bool(getattr(settings, "UPYA_WEBHOOK_API_KEY", "") or getattr(settings, "UPYA_WEBHOOK_BASIC_USER", ""))
    discrepancies = reconcile_with_local()[:50] if UpyaContract.objects.exists() else []
    context = {
        "title": "Upya",
        "page_heading": "Upya",
        "check": check,
        "verdict": diagnosis(check, fresh),
        "areas": _areas(check),
        "failures": [r for r in rows(check) if not r["ok"] and not r["message"].startswith("Not asked")],
        "hints": ((check.results.get("setup") or {}).get("hints") or []) if check else [],
        "login_refused": any(r.get("code") == "AUTHENTICATION" for r in rows(check)),
        "checklist": _checklist(check, fresh, webhook_secured, discrepancies),
        "running": fresh["last_attempt"] is not None and fresh["last_attempt"].status == UpyaSyncRun.STATUS_RUNNING,
        "configured": manage_configured(),
        "webhook_secured": webhook_secured,
        "fresh": fresh,
        "runs": recent_runs,
        "deliveries": deliveries,
        "discrepancies": discrepancies,
        "taken_out": PaymentContract.everything.filter(archived_at__isnull=False).order_by("-archived_at")[:50],
        "webhook_url": request.build_absolute_uri("/integrations/upya/webhook/"),
    }
    return render(request, "upya_sync/health.html", context)


@hq_required(sensitive=True)
@require_POST
def not_in_upya(request):
    """Take a contract Upya does not have out of Tenga, or put one back."""
    from portal.models import PaymentContract
    from portal.retire import CannotRetire, put_back, retire

    raw = request.POST.get("contract", "")
    contract = PaymentContract.everything.filter(pk=raw if raw.isascii() and raw.isdecimal() and len(raw) < 18 else 0).first()
    if contract is None:
        messages.error(request, "That contract was not found.")
    elif request.POST.get("action") == "put_back":
        put_back(contract, request.user)
        messages.success(request, f"{contract.contract_number} is back in Tenga.")
    else:
        try:
            retire(contract, request.user)
            messages.success(request, f"{contract.contract_number} is out of Tenga. You can put it back below.")
        except CannotRetire as e:
            messages.error(request, f"{contract.contract_number}: {e}")
    return redirect("upya_health")


@hq_required(sensitive=True)
@require_POST
def manual_refresh(request):
    if not manage_configured():
        messages.error(request, "Upya isn't connected yet. Add the Upya Manage username and password in the server settings.")
        return redirect("upya_health")
    full = request.POST.get("mode") == "full"
    try:
        run = start_sync(full=full, trigger="manual", user=request.user)
    except SyncAlreadyRunning:
        messages.info(request, "A refresh is already running. This page will show the result when it finishes.")
        return redirect("upya_health")
    AuditLog.objects.create(
        user=request.user, action="upya_manual_sync", object_type="UpyaSyncRun", object_id=str(run.pk),
        detail={"mode": run.mode, "status": run.status},
    )
    messages.info(request, "Copying from Upya now. The result appears under Recent activity when it finishes.")
    return redirect("upya_health")


@hq_required
def portfolio(request):
    refresh_if_due()
    data = build_portfolio()
    return render(request, "upya_sync/portfolio.html", {
        "title": "Portfolio", "page_heading": "Portfolio", "p": data, "fresh": freshness(),
        "configured": manage_configured(),
        "verdict": diagnosis(latest_check(), freshness()),
    })


@hq_required(sensitive=True)
def review_contracts(request):
    """HQ says which Upya contracts are real business and which were tests. Only real ones are counted anywhere."""
    from django.db.models import Max, Q

    from . import reporting

    if request.method == "POST":
        mark, ids = request.POST.get("mark"), request.POST.getlist("contract")
        chosen = UpyaContract.objects.filter(pk__in=[i for i in ids if i.isdigit()])
        numbers = list(chosen.values_list("contract_number", flat=True))
        if mark in (UpyaContract.REVIEW_REAL, UpyaContract.REVIEW_TEST) and numbers:
            chosen.update(review=mark, reviewed_by=request.user, reviewed_at=timezone.now())
            AuditLog.objects.create(user=request.user, action="upya_contracts_reviewed", object_type="UpyaContract",
                                    object_id="", detail={"marked": mark, "contracts": numbers})
            reporting.take_snapshot()
            messages.success(request, f"{len(numbers)} marked {mark.title()}.")
        else:
            messages.error(request, "Select at least one contract.")
        return redirect(f"{request.path}?show={request.POST.get('show', 'waiting')}")

    show = request.GET.get("show") if request.GET.get("show") in ("real", "test") else "waiting"
    rows = UpyaContract.objects.filter(review="" if show == "waiting" else show, missing_since__isnull=True).annotate(
        last_paid=Max("payments__paid_at", filter=Q(payments__status__in=UpyaPayment.CONFIRMED_STATUSES)))
    return render(request, "upya_sync/review.html", {
        "page_heading": "Review Upya contracts", "rows": rows, "show": show, "cover": reporting.coverage()})


# ── HQ: contracts sent to Upya ───────────────────────────────────────────────

def _go_live_steps(check) -> list[dict]:
    """What must be true before Tenga sends contracts, each read from its real source."""
    from core.operating_mode import is_connected
    from deals.models import DeviceDeal

    offers = DeviceDeal.objects.filter(is_active=True, publication_status=DeviceDeal.STATUS_PUBLISHED)
    from .publishing import is_ready

    total, matched = offers.count(), sum(is_ready(o) for o in offers.select_related("brand"))
    return [
        {"done": bool(check and check.ok), "text": "Upya accepts Tenga's login"},
        {"done": freshness()["last_success"] is not None, "text": "Existing Upya contracts copied, so none is made twice"},
        {"done": bool(total) and matched == total, "text": f"Phones with checked Upya deals ({matched} of {total})"},
        {"done": is_connected(), "text": "Connected mode on (TENGA_OPERATING_MODE=connected on the server)"},
        {"done": bool(getattr(settings, "UPYA_WRITES_ENABLED", False)), "text": "Sending on (UPYA_WRITES_ENABLED=true on the server)"},
    ]


def _transfer_action(request):
    from applications.models import FinancingApplication

    from . import linking, outbox
    from .models import UpyaOutboxItem

    do = request.POST.get("do", "")
    if do in ("link", "send"):
        app = FinancingApplication.objects.filter(pk=request.POST.get("application_id"), review_status="approved",
                                                  upya_contract_number="").first()
        if app is None:
            messages.info(request, "That application is already in Upya.")
            return
        if do == "link":
            number = request.POST.get("contract_number", "")
            done = linking.link_existing(app, number)
            text = f"Linked to Upya contract {number}." if done else "Not linked. The IMEI must be the same in both."
        else:
            # Never before the copy exists: an earlier approval may already have been typed into Upya by hand.
            done = freshness()["last_success"] is not None and outbox.enqueue_onboarding(app) > 0
            text = "Queued for Upya." if done else "Not queued. Finish the steps at the top first."
        if done:
            AuditLog.objects.create(user=request.user, action=f"upya_contract_{do}", object_type="FinancingApplication",
                                    object_id=str(app.pk), detail={"contract": request.POST.get("contract_number", "")})
        (messages.success if done else messages.error)(request, text)
        return
    item = UpyaOutboxItem.objects.filter(pk=request.POST.get("item_id")).first()
    if item and item.status not in (UpyaOutboxItem.ST_SUCCEEDED, UpyaOutboxItem.ST_IN_FLIGHT):
        # Safe: every attempt looks the record up in Upya before any create.
        item.status, item.next_attempt_at = UpyaOutboxItem.ST_PENDING, timezone.now()
        item.save(update_fields=["status", "next_attempt_at", "updated_at"])
        AuditLog.objects.create(user=request.user, action="upya_outbox_retry", object_type="UpyaOutboxItem",
                                object_id=str(item.pk), detail={})
        outbox.send_soon()
        messages.success(request, "Queued. It will check Upya first, then continue.")


@hq_required
def outbox_worklist(request):
    from core.operating_mode import is_connected, upya_writes_allowed

    from .linking import unlinked_approvals
    from .models import UpyaOutboxItem
    from .outbox import send_if_due

    if request.method == "POST":
        _transfer_action(request)
        return redirect(f"{request.path}?status={request.GET.get('status', '')}")

    send_if_due()
    status = request.GET.get("status", "")
    items = UpyaOutboxItem.objects.select_related("application").order_by("-updated_at")
    if status == "attention":
        items = items.filter(status__in=[UpyaOutboxItem.ST_RECONCILE, UpyaOutboxItem.ST_FAILED, UpyaOutboxItem.ST_HELD])
    elif status:
        items = items.filter(status=status)
    return render(request, "upya_sync/outbox.html", {
        "page_heading": "Contracts to Upya", "items": items[:200], "status": status,
        "connected": is_connected(), "writes_allowed": upya_writes_allowed(),
        "copied": freshness()["last_success"] is not None,
        "steps": _go_live_steps(latest_check()), "unlinked": unlinked_approvals(),
    })


def _phone_action(request):
    """One change from the phones page. Returns the sentence to show; raises ValueError when it cannot be done."""
    from deals.models import DeviceDeal

    from . import publishing
    from .linking import refresh_deals
    from .models import UpyaDeal, UpyaOfferDeal, UpyaRecord
    from .services import refresh_products

    do = request.POST.get("do", "")
    if do == "refresh":
        return f"{refresh_products()} phones and {refresh_deals()} deals read from Upya."
    offer = DeviceDeal.objects.select_related("brand").filter(pk=request.POST.get("offer_id")).first()
    if offer is None:
        raise ValueError("That phone is not on sale.")
    if do == "phone":
        reference = request.POST.get("product_reference", "").strip()
        if reference and not UpyaRecord.objects.filter(kind="products", number=reference).exists():
            raise ValueError("Choose a phone from the list.")
        before = offer.upya_product_reference
        DeviceDeal.objects.filter(pk=offer.pk).update(upya_product_reference=reference)
        AuditLog.objects.create(user=request.user, action="upya_phone_matched", object_type="DeviceDeal",
                                object_id=str(offer.pk), detail={"before": before, "after": reference})
        return f"{offer.display_name} saved."
    term = request.POST.get("term", "")
    if not term.isdigit() or int(term) not in offer.offered_terms():
        raise ValueError("That plan is not on sale for this phone.")
    if do == "create":
        row = publishing.publish(offer, int(term), user=request.user)
    elif do == "adopt":
        number = request.POST.get("deal_number", "")
        if not UpyaDeal.objects.filter(deal_number=number, product_reference=offer.upya_product_reference).exists():
            raise ValueError("Choose a deal for this phone from the list.")
        row = publishing.adopt(offer, int(term), number, user=request.user)
    else:
        raise ValueError("Nothing was changed.")
    AuditLog.objects.create(user=request.user, action=f"upya_deal_{do}", object_type="UpyaOfferDeal", object_id=str(row.pk),
                            detail={"deal": row.deal_number, "status": row.status, "total": str(row.total)})
    if row.status != UpyaOfferDeal.VERIFIED:
        raise ValueError(row.last_error or "Upya is still being checked.")
    return f"{offer.display_name}, {term} months: ready. Upya deal {row.deal_number} has the same price."


@hq_required(sensitive=True)
def phone_links(request):
    """Give each phone and plan Tenga sells its own Upya deal with the same money."""
    from deals.models import DeviceDeal

    from . import publishing
    from .models import UpyaDeal, UpyaRecord

    if request.method == "POST":
        try:
            messages.success(request, _phone_action(request))
        except (ValueError, UpyaError) as exc:
            messages.error(request, str(exc))
        return redirect("upya_phone_links")

    fixed = list(UpyaDeal.objects.filter(total_cost__isnull=False, status__iexact="Active").exclude(product_reference=""))
    offers = DeviceDeal.objects.filter(is_active=True).exclude(publication_status=DeviceDeal.STATUS_RETIRED).select_related("brand")
    rows = [{"offer": o, "plans": publishing.plans(o), "ready": publishing.is_ready(o),
             "existing": [d for d in fixed if d.product_reference == o.upya_product_reference]} for o in offers]
    return render(request, "upya_sync/phone_links.html", {
        "page_heading": "Phones and deals", "rows": rows, "check": latest_check(),
        "products": UpyaRecord.objects.filter(kind="products").order_by("name"),
        "can_create": publishing.publishing_allowed()})


# ── HQ: contract detail and PayTrigger set-up ────────────────────────────────

@hq_required(sensitive=True)
def contract_detail(request, number):
    from .registers import contract_detail as page

    return page(request, number)


@hq_required
def paytrigger_setup(request):
    """What is still missing before PayTrigger can be connected. Reads only."""
    from django.urls import reverse

    from .registers import paytrigger_state

    state = paytrigger_state()
    return render(request, "upya_sync/paytrigger.html", {
        "page_heading": "PayTrigger", "state": state, "callback": request.get_host() + reverse("webhook_paytrigger"),
        "steps": [
            {"done": True, "title": "API document", "text": "PayTrigger Partner API, 18 May 2026. Tenga follows it and sends nothing it does not describe"},
            {"done": state["key"], "title": "New key on the server", "text": "Render, Environment, PAYTRIGGER_API_KEY. The old key was seen in a picture, so it must be replaced"},
            {"done": state["answered"], "title": "Server address on PayTrigger's whitelist", "text": "PayTrigger answers only listed addresses. Send Render's outbound IPs to the account manager, then run paytrigger_check"},
            {"done": state["heard"] is not None, "title": "Test call received", "text": "Paste the callback address in PayTrigger and press Test callback URL"},
            {"done": state["verified"], "title": "Signed call checked", "text": "A real status call whose signature matched the key"},
            {"done": state["live"], "title": "Upya agrees", "text": "Ask Upya if it uses this key. Two systems must not control one phone"},
            {"done": state["test_phones"] > 0, "title": "One test phone", "text": "A phone with no customer, listed in PAYTRIGGER_TEST_IMEIS"},
            {"done": state["live"], "title": "Live commands", "text": "PAYTRIGGER_LIVE_COMMANDS=true, only after the steps above and the owner's approval"},
        ]})
