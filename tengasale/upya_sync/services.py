"""
Upya → Tenga portfolio synchronisation.

* Full import walks every page of contracts, assets and payments.
* Incremental sync asks only for records changed since the last success
  (contracts/assets: updatedAt; payments: date), minus an overlap window so
  records written while the previous run was in flight are never missed.
  Payments use a wider look-back because Upya can later reverse a payment.
* Every write is an upsert keyed on Upya's own identifier, so running the
  same sync twice, or replaying a webhook, never duplicates anything.
* One collection failing does not lose the others' progress; the run is
  recorded as partly failed with an operator-safe message.
* Only one sync runs at a time (database lock on the running row).
"""
from __future__ import annotations

import hashlib
import logging
import threading
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.db import connection, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .client import UpyaError, UpyaManageClient
from .models import UpyaAsset, UpyaContract, UpyaPayment, UpyaSyncRun

logger = logging.getLogger(__name__)

INCREMENTAL_OVERLAP = timedelta(minutes=15)
PAYMENT_LOOKBACK = timedelta(days=45)
STALE_RUN_AFTER = timedelta(minutes=30)
STALE_DATA_AFTER = timedelta(hours=3)
AUTO_REFRESH_EVERY = timedelta(minutes=30)


class SyncAlreadyRunning(Exception):
    pass


# ── field helpers ─────────────────────────────────────────────────────────────

def _dec(value) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None


def _int(value) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _dt(value):
    if not value or not isinstance(value, str):
        return None
    parsed = parse_datetime(value.replace("Z", "+00:00"))
    if parsed is None:
        return None
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, timezone.utc)
    return parsed


def _get(d, path, default=None):
    cur = d
    for part in path.split("."):
        if not isinstance(cur, dict):
            return default
        cur = cur.get(part)
    return default if cur is None else cur


def _name(profile) -> str:
    profile = profile or {}
    return " ".join(p for p in (profile.get("firstName"), profile.get("lastName")) if p).strip()


# ── mapping (Upya field → mirror field, verbatim) ────────────────────────────

def contract_fields(c: dict) -> dict:
    client = c.get("client") or {}
    asset = c.get("asset") or {}
    product = c.get("product") or {}
    agent = c.get("agent") or {}
    contact = client.get("contact") or {}
    paid_off = c.get("paidOff") or {}
    written_off = c.get("writtenOff") or {}
    repossessed = c.get("repossessed") or {}
    return {
        "upya_id": str(c.get("_id") or ""),
        "contract_type": str(c.get("type") or ""),
        "status": str(c.get("status") or ""),
        "client_number": str(client.get("clientNumber") or ""),
        "client_name": _name(client.get("profile")),
        "client_mobile": str(contact.get("mobile") or contact.get("fullNumber") or ""),
        "payg_number": str(c.get("paygNumber") or asset.get("paygNumber") or ""),
        "serial_number": str(asset.get("serialNumber") or ""),
        "product_name": str(product.get("name") or c.get("dealName") or ""),
        "product_reference": str(product.get("productReference") or ""),
        "manufacturer": str(product.get("manufacturer") or ""),
        "deal_name": str(c.get("dealName") or ""),
        "agent_number": str(agent.get("agentNumber") or ""),
        "agent_name": _name(agent.get("profile")),
        "currency": str(c.get("ccy") or ""),
        "total_cost": _dec(c.get("totalCost")),
        "total_paid": _dec(c.get("totalPaid")),
        "remaining_debt": _dec(c.get("remainingDebt")),
        "unused_balance": _dec(c.get("unUsedBalance")),
        "upfront_payment": _dec(_get(c, "pricingSchedule.upfrontPayment")),
        "upfront_days": _int(_get(c, "pricingSchedule.upfrontDays")),
        "recurrent_payment": _dec(_get(c, "pricingSchedule.recurrentPayment")),
        "min_payment": _dec(_get(c, "pricingSchedule.minPayment")),
        "frequency_days": _int(_get(c, "pricingSchedule.freq")),
        "cost_of_goods": _dec(_get(c, "loanSchedule.costOfGoods")),
        "duration": _int(_get(c, "loanSchedule.duration")),
        "periods_paid": _dec(c.get("periodsPaid")),
        "periods_left": _dec(c.get("periodsLeft")),
        "signing_date": _dt(c.get("signingDate")),
        "next_status_update": _dt(c.get("nextStatusUpdate")),
        "next_due_date": _dt(c.get("nextDueDate")),
        "last_status_update": _dt(c.get("lastStatusUpdate")),
        "paid_off_date": _dt(c.get("paidOffDate") or paid_off.get("date")),
        "write_off_date": _dt(c.get("writeOffDate") or written_off.get("date")),
        "repossession_date": _dt(c.get("repossessionDate") or repossessed.get("date")),
        "upya_updated_at": _dt(c.get("updatedAt")),
        "raw": c,
    }


def payment_fingerprint(p: dict) -> str:
    if p.get("_id"):
        return str(p["_id"])[:64]
    contract_number = p.get("contractNumber") or _get(p, "contract.contractNumber") or ""
    basis = "|".join(str(x) for x in (contract_number, p.get("transactionId") or "", p.get("date") or "", p.get("amount") or ""))
    return hashlib.sha256(basis.encode()).hexdigest()


def payment_fields(p: dict) -> dict:
    return {
        "contract_number": str(p.get("contractNumber") or _get(p, "contract.contractNumber") or ""),
        "paid_at": _dt(p.get("date")),
        "amount": _dec(p.get("amount")) or Decimal("0"),
        "currency": str(p.get("ccy") or ""),
        "status": str(p.get("status") or "").upper(),
        "payment_type": str(p.get("type") or "")[:60],
        "operator": str(p.get("operator") or "")[:60],
        "source": str(p.get("source") or "")[:60],
        "transaction_id": str(p.get("transactionId") or "")[:120],
        "payment_reference": str(p.get("paymentReference") or "")[:120],
        "days": _dec(p.get("days")),
        "is_down_payment": bool(p.get("isDownPayment")),
        "raw": p,
    }


def asset_fields(a: dict) -> dict:
    product = a.get("product") or {}
    return {
        "imei2": str(a.get("imei2") or ""),
        "payg_number": str(a.get("paygNumber") or ""),
        "status": str(a.get("status") or ""),
        "product_name": str(product.get("name") or ""),
        "manufacturer": str(product.get("manufacturer") or ""),
        "contract_number": str(_get(a, "contract.contractNumber") or ""),
        "purchase_price": _dec(a.get("purchasePrice")),
        "book_value": _dec(a.get("bookValue")),
        "lockable": a.get("lockable") if isinstance(a.get("lockable"), bool) else None,
        "license_provider": str(a.get("licenseProvider") or "")[:60],
        "managed_by": str(a.get("managedBy") or "")[:60],
        "next_locking_date": _dt(a.get("nextLockingDate")),
        "upya_updated_at": _dt(a.get("updatedAt") or a.get("lastUpdate")),
        "raw": a,
    }


# ── upserts (idempotent) ─────────────────────────────────────────────────────

def _upsert(model, key: dict, fields: dict) -> bool:
    now = timezone.now()
    _, created = model.objects.update_or_create(**key, defaults={**fields, "synced_at": now})
    return created


def upsert_contract(record: dict) -> bool | None:
    number = record.get("contractNumber")
    if not number:
        return None
    return _upsert(UpyaContract, {"contract_number": str(number)}, contract_fields(record))


def upsert_payment(record: dict) -> bool | None:
    fields = payment_fields(record)
    if not fields["contract_number"]:
        return None
    fields["contract"] = UpyaContract.objects.filter(contract_number=fields["contract_number"]).first()
    return _upsert(UpyaPayment, {"fingerprint": payment_fingerprint(record)}, fields)


def upsert_asset(record: dict) -> bool | None:
    serial = record.get("serialNumber")
    if not serial:
        return None
    return _upsert(UpyaAsset, {"serial_number": str(serial)}, asset_fields(record))


UPSERTS = {"contracts": upsert_contract, "assets": upsert_asset, "payments": upsert_payment}
ORDER = ("contracts", "assets", "payments")  # payments link to contracts


# ── runs ─────────────────────────────────────────────────────────────────────

def last_success():
    return UpyaSyncRun.objects.filter(status=UpyaSyncRun.STATUS_SUCCESS).order_by("-started_at").first()


def _claim_run(mode: str, trigger: str, user=None) -> UpyaSyncRun:
    with transaction.atomic():
        running = (
            UpyaSyncRun.objects.select_for_update()
            .filter(status=UpyaSyncRun.STATUS_RUNNING)
            .order_by("-started_at")
            .first()
        )
        if running and running.started_at > timezone.now() - STALE_RUN_AFTER:
            raise SyncAlreadyRunning("A Upya sync is already running.")
        if running:  # abandoned (process died): close it honestly
            running.status = UpyaSyncRun.STATUS_FAILED
            running.finished_at = timezone.now()
            running.errors = (running.errors or []) + ["Abandoned: the sync process stopped before finishing."]
            running.save(update_fields=["status", "finished_at", "errors"])
        return UpyaSyncRun.objects.create(mode=mode, trigger=trigger, triggered_by=user)


def _incremental_query(collection: str, since):
    if since is None:
        return {}
    if collection == "payments":
        start = min(since - INCREMENTAL_OVERLAP, timezone.now() - PAYMENT_LOOKBACK)
        return {"date": {"$gte": start.isoformat()}}
    return {"updatedAt": {"$gte": (since - INCREMENTAL_OVERLAP).isoformat()}}


def _open_run(full: bool, trigger: str, user) -> UpyaSyncRun:
    previous = None if full else last_success()
    mode = UpyaSyncRun.MODE_FULL if previous is None else UpyaSyncRun.MODE_INCREMENTAL
    run = _claim_run(mode, trigger, user)
    run.since = previous.started_at if previous else None
    run.save(update_fields=["since"])
    return run


def run_sync(*, full: bool = False, trigger: str = "command", user=None, client: UpyaManageClient | None = None,
             per_page: int = 1000) -> UpyaSyncRun:
    return _execute(_open_run(full, trigger, user), client, per_page)


def start_sync(*, full: bool = False, trigger: str = "manual", user=None) -> UpyaSyncRun:
    """Claim the run now, copy in the background: a whole portfolio takes longer than a web request may."""
    run = _open_run(full, trigger, user)

    def work():
        try:
            _execute(run, None, 1000)
            if run.status == UpyaSyncRun.STATUS_SUCCESS:
                from .linking import refresh_deals

                try:
                    refresh_deals()
                except UpyaError as exc:  # the copy itself succeeded; deals are read again next time
                    logger.warning("upya_deals_refresh_failed error=%s", exc)
        except Exception:
            logger.exception("upya_sync_background_crashed run=%s", run.pk)
            UpyaSyncRun.objects.filter(pk=run.pk, status=UpyaSyncRun.STATUS_RUNNING).update(
                status=UpyaSyncRun.STATUS_FAILED, finished_at=timezone.now(),
                errors=["The refresh stopped unexpectedly; see server logs."])
        finally:
            connection.close()

    transaction.on_commit(lambda: threading.Thread(target=work, name="upya-sync", daemon=True).start())
    return run


def refresh_if_due() -> UpyaSyncRun | None:
    """Keep the copy current while HQ is using it, without a paid scheduler.

    Runs only when Upya's last real check succeeded, at most every 30 minutes.
    """
    from .verification import latest_check

    check = latest_check()
    if check is None or not check.ok:
        return None
    attempt = UpyaSyncRun.objects.order_by("-started_at").first()
    if attempt and attempt.started_at > timezone.now() - AUTO_REFRESH_EVERY:
        return None
    try:
        return start_sync(trigger="auto")
    except SyncAlreadyRunning:
        return None


def _execute(run: UpyaSyncRun, client: UpyaManageClient | None, per_page: int) -> UpyaSyncRun:
    since = run.since
    client = client or UpyaManageClient()
    counts, errors = {}, []
    failed_collections = 0

    for collection in ORDER:
        tally = {"fetched": 0, "created": 0, "updated": 0, "skipped": 0}
        counts[collection] = tally
        upsert = UPSERTS[collection]
        try:
            for page in client.iter_search(collection, _incremental_query(collection, since), per_page=per_page):
                with transaction.atomic():
                    for record in page.data:
                        tally["fetched"] += 1
                        created = upsert(record)
                        if created is None:
                            tally["skipped"] += 1
                        elif created:
                            tally["created"] += 1
                        else:
                            tally["updated"] += 1
                if page.page == 1:
                    tally["upya_total"] = page.total
        except UpyaError as exc:
            failed_collections += 1
            msg = f"{collection}: {exc}"
            if getattr(exc, "request_id", ""):
                msg += f" (Upya request {exc.request_id})"
            errors.append(msg)
            logger.warning("upya_sync_collection_failed collection=%s error=%s", collection, exc)
        except Exception:  # never leave a run 'running' because of a bug
            failed_collections += 1
            errors.append(f"{collection}: unexpected error while saving; see server logs.")
            logger.exception("upya_sync_collection_crashed collection=%s", collection)

    if failed_collections == 0:
        run.status = UpyaSyncRun.STATUS_SUCCESS
    elif failed_collections == len(ORDER):
        run.status = UpyaSyncRun.STATUS_FAILED
    else:
        run.status = UpyaSyncRun.STATUS_PARTIAL
    run.counts, run.errors = counts, errors
    run.finished_at = timezone.now()
    run.requests_made = client.requests_made
    run.save()
    return run


def refresh_contract(contract_number: str, *, client: UpyaManageClient | None = None) -> bool:
    """Re-read one contract (and its recent payments) from Upya. Used by webhooks."""
    client = client or UpyaManageClient()
    record = client.get("contracts", contract_number)
    if not isinstance(record, dict) or not record.get("contractNumber"):
        return False
    with transaction.atomic():
        upsert_contract(record)
        for page in client.iter_search("payments", {"contractNumber": contract_number}, per_page=500):
            for payment in page.data:
                payment.setdefault("contractNumber", contract_number)
                upsert_payment(payment)
    return True


def freshness() -> dict:
    """What an operator needs to know about how current the mirror is."""
    success = last_success()
    attempt = UpyaSyncRun.objects.order_by("-started_at").first()
    now = timezone.now()
    age = (now - success.finished_at) if success and success.finished_at else None
    return {
        "last_success": success,
        "last_attempt": attempt,
        "age": age,
        "is_stale": age is None or age > STALE_DATA_AFTER,
        "has_data": UpyaContract.objects.exists(),
        "last_failed": attempt is not None and attempt.status in (UpyaSyncRun.STATUS_FAILED, UpyaSyncRun.STATUS_PARTIAL),
    }
