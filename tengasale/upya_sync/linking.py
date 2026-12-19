"""Ties one Tenga contract to its live Upya contract.

Sending is upya_sync.outbox. This module is the other direction: it reads the
contract, unit and payments back from Upya and lets Tenga's own steps move only
on what Upya reports. It never writes to Upya and never invents a figure.
"""
from __future__ import annotations

import logging
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from core.operating_mode import is_connected

from .client import UpyaError, UpyaManageClient, manage_configured
from .models import UpyaAsset, UpyaContract, UpyaDeal

logger = logging.getLogger(__name__)
REFRESH_EVERY = timedelta(seconds=30)
DEPOSIT_TOLERANCE = Decimal("1")  # MWK; covers rounding only


# ── Upya deals (pricing terms) ───────────────────────────────────────────────

def deal_fields(d: dict) -> dict:
    from .services import _dec, _get, _int

    product = d.get("eligibleProduct") if isinstance(d.get("eligibleProduct"), dict) else {}
    return {
        "name": str(d.get("dealName") or "")[:160],
        "version": _int(d.get("dealVersion")),
        "deal_type": str(d.get("type") or "")[:20],
        "status": str(d.get("status") or "")[:20],
        "currency": str(d.get("ccy") or "")[:5],
        "total_cost": _dec(d.get("totalCost")),
        "upfront": _dec(_get(d, "pricingSchedule.upfront")),
        "recurring": _dec(_get(d, "pricingSchedule.recurring")),
        "every_days": _int(_get(d, "pricingSchedule.days")),
        "product_name": str(product.get("name") or "")[:160],
        "product_reference": str(product.get("productReference") or "")[:80],
        "no_approval_needed": d.get("noApprovalNeeded") if isinstance(d.get("noApprovalNeeded"), bool) else None,
        "raw": d,
    }


def refresh_deals(client: UpyaManageClient | None = None) -> int:
    """Copy every Upya deal. Keeps the newest version when Upya lists several."""
    client = client or UpyaManageClient()
    newest: dict[str, dict] = {}
    for page in client.iter_search("deals", {}, per_page=500):
        for d in page.data:
            number = str(d.get("dealNumber") or "")
            if number and int(d.get("dealVersion") or 0) >= int((newest.get(number) or {}).get("dealVersion") or 0):
                newest[number] = d
    with transaction.atomic():
        for number, d in newest.items():
            UpyaDeal.objects.update_or_create(deal_number=number, defaults={**deal_fields(d), "synced_at": timezone.now()})
    return len(newest)


def terms_problem(application) -> str:
    """Why this application must not be sent with its mapped Upya deal. Empty when the terms agree.

    The customer accepts Tenga's figures, so Upya must be about to charge the same ones.
    """
    from .publishing import deal_for

    ready = deal_for(application)
    if ready is None:
        return "This phone and plan has no checked Upya deal yet"
    number = ready.deal_number
    deal = UpyaDeal.objects.filter(deal_number=number).first()
    if deal is None:
        return "The Upya deal has not been read yet"
    if deal.status and deal.status.lower() != "active":
        return f"Upya deal {number} is not active"
    if ready.deal_version and deal.version and deal.version != ready.deal_version:
        return f"Upya deal {number} was changed after it was checked"
    from core.commercial import pricing_from_application

    pricing = pricing_from_application(application)
    if not pricing:
        return "This application has no complete price"
    wrong = []
    for words, ours, theirs in (("total", pricing["contract_total"], deal.total_cost),
                                ("deposit", pricing["deposit_required"], deal.upfront)):
        if theirs is None:
            wrong.append(f"Upya gives no {words}")
        elif abs(Decimal(ours) - theirs) > DEPOSIT_TOLERANCE:
            wrong.append(f"{words} MWK {Decimal(ours):,.0f} here, {theirs:,.0f} in Upya")
    return ("Terms differ: " + "; ".join(wrong))[:200] if wrong else ""


# ── one contract, live ───────────────────────────────────────────────────────

def mirror_for(application) -> UpyaContract | None:
    number = getattr(application, "upya_contract_number", "") or ""
    return UpyaContract.objects.filter(contract_number=number).first() if number else None


def attached_unit(application, imei: str) -> UpyaAsset | None:
    """Upya's unit for this IMEI, only when Upya has it on this application's own contract."""
    number = getattr(application, "upya_contract_number", "") or ""
    if not number or not imei:
        return None
    return UpyaAsset.objects.filter(serial_number=imei, contract_number=number).first()


def deposit_paid_in_upya(application) -> bool:
    mirror = mirror_for(application)
    if mirror is None or mirror.total_paid is None or mirror.upfront_payment is None:
        return False
    return mirror.total_paid >= mirror.upfront_payment


def refresh_application(application, *, client=None, force=False) -> str:
    """Read this contract from Upya now. Returns '' or a short reason it could not be read."""
    number = getattr(application, "upya_contract_number", "") or ""
    if not number:
        return "Upya has not given this contract its number yet."
    if not manage_configured():
        return "Upya is not connected."
    mirror = mirror_for(application)
    if not force and mirror and mirror.synced_at > timezone.now() - REFRESH_EVERY:
        return ""
    from .services import refresh_contract, upsert_asset

    client = client or UpyaManageClient(max_retries=1)
    try:
        if not refresh_contract(number, client=client):
            return "Upya has no contract with this number."
        imei = application.imei_number
        if imei:
            page = client.search_page("assets", {"serialNumber": imei}, per_page=2)
            for unit in page.data:
                upsert_asset(unit)
    except UpyaError as exc:
        return str(exc)
    apply_to_tenga(application)
    return ""


def apply_to_tenga(application) -> None:
    """Copy Upya's identifiers onto Tenga's contract. Money stays in Upya's own copy."""
    mirror = mirror_for(application)
    if mirror is None:
        return
    pc = getattr(application, "payment_contract", None) if hasattr(application, "payment_contract") else None
    if pc is None:
        return
    changed = []
    if pc.provider_contract_reference != mirror.contract_number:
        pc.provider_contract_reference = mirror.contract_number
        changed.append("provider_contract_reference")
    payg = mirror.payg_number
    taken = payg and type(pc).objects.filter(payg_number=payg).exclude(pk=pc.pk).exists()
    if payg and pc.payg_number != payg and not taken:
        pc.payg_number = payg
        changed.append("payg_number")
    if changed:
        pc.save(update_fields=changed)


def complete_if_ready(application, user=None) -> bool:
    """Finish the Tenga contract once every step is confirmed, including Upya's. Connected mode only, once only."""
    if not is_connected():
        return False
    from commissions.services import process_contract_completion
    from contracts.handover import readiness
    from contracts.models import Contract

    with transaction.atomic():
        contract = Contract.objects.select_for_update().filter(application=application).first()
        if contract is None or contract.status == Contract.STATUS_COMPLETE or not readiness(contract).ready:
            return False
        contract.phone_locked = contract.deposit_paid = True
        contract.status = Contract.STATUS_COMPLETE
        contract.save(update_fields=["phone_locked", "deposit_paid", "status", "updated_at"])
        application.status = "contract_complete"
        application.save(update_fields=["status"])
        process_contract_completion(application)
    try:
        from services.contracts.completion import handle_contract_completion

        handle_contract_completion(contract, triggered_by=user)
    except Exception:
        logger.exception("Completion documents failed for contract %s", contract.pk)
    return True


def on_upya_change(contract_number: str) -> None:
    """After a webhook refreshed a contract: move the matching Tenga contract if Upya's answer allows it."""
    from applications.models import FinancingApplication

    app = FinancingApplication.objects.filter(upya_contract_number=contract_number).first()
    if app and refresh_application(app, force=True) == "":
        complete_if_ready(app)


# ── approvals made before the connection ─────────────────────────────────────

def unlinked_approvals():
    """Approved in Tenga, with no Upya number and nothing queued. Each with any Upya contract on the same phone."""
    from applications.models import FinancingApplication

    apps = (FinancingApplication.objects
            .filter(review_status="approved", upya_contract_number="", upya_outbox_items__isnull=True)
            .exclude(status__in=["rejected", "cancelled"]).select_related("deal").order_by("-reviewed_at")[:50])
    out = []
    for app in apps:
        found = UpyaContract.objects.filter(serial_number=app.imei_number).first() if app.imei_number else None
        out.append({"app": app, "match": found})
    return out


def link_existing(application, contract_number: str) -> bool:
    """Adopt a contract already made in Upya. Refused unless Upya has this application's own IMEI on it."""
    from core.contract_numbers import is_upya_client_number, is_upya_contract_number

    from applications.models import FinancingApplication

    mirror = UpyaContract.objects.filter(contract_number=contract_number).first()
    if (mirror is None or not application.imei_number or mirror.serial_number != application.imei_number
            or not is_upya_contract_number(contract_number)
            or FinancingApplication.objects.filter(upya_contract_number=contract_number).exclude(pk=application.pk).exists()):
        return False
    values = {"upya_contract_number": contract_number}
    if is_upya_client_number(mirror.client_number):
        values["upya_client_number"] = mirror.client_number
    FinancingApplication.objects.filter(pk=application.pk).update(**values)
    application.refresh_from_db()
    apply_to_tenga(application)
    return True
