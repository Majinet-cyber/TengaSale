"""Safe, retryable Upya onboarding writes (client → contract).

Only two documented operations are implemented (docs/upya-openapi-v1.yaml):

* ``POST /clients`` with our own ``clientNumber`` (unique in Upya). After a
  timeout we look it up with ``GET /clients/{clientNumber}`` before any retry.
* ``POST /contracts`` with ``externalId`` = our stable reference. Before every
  create, and after a timeout, we search ``{"externalId": ...}``; a found
  contract is adopted instead of creating another.

Network calls never run inside a database transaction or row lock. Nothing is
sent unless ``core.operating_mode.upya_writes_allowed()``; demo records are
never enqueued. Approval, signature and activation remain Upya's own steps:
Tenga's decision is never sent as an Upya approval.
"""

from __future__ import annotations

import logging
import random
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from core.contract_numbers import is_upya_client_number, is_upya_contract_number
from core.operating_mode import is_connected, upya_writes_allowed

from .models import UpyaOutboxItem

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 8


def external_id_for(application) -> str:
    """Hidden foreign key so a retry finds the record instead of creating another.
    Never shown to people; Upya issues the client (C#########) and contract
    (A########) numbers that everyone sees."""
    return f"tenga:{application.pk}"


def enqueue_onboarding(application) -> int:
    """Call inside the approval transaction. Idempotent; connected mode only."""
    if not is_connected():
        return 0
    made = 0
    for op in (UpyaOutboxItem.OP_CREATE_CLIENT, UpyaOutboxItem.OP_CREATE_CONTRACT):
        _, created = UpyaOutboxItem.objects.get_or_create(
            operation_key=f"{op}:{application.pk}",
            defaults={"operation": op, "application": application},
        )
        made += int(created)
    return made


def _backoff(attempts: int) -> timedelta:
    return timedelta(seconds=min(30 * (2 ** attempts), 3600) + random.uniform(0, 5))


def _claim_due(now, limit):
    with transaction.atomic():
        items = list(
            UpyaOutboxItem.objects.select_for_update(skip_locked=True)
            .filter(status__in=[UpyaOutboxItem.ST_PENDING, UpyaOutboxItem.ST_HELD], next_attempt_at__lte=now)
            .order_by("created_at")[:limit]
        )
        for it in items:
            it.status = UpyaOutboxItem.ST_IN_FLIGHT
            it.attempts += 1
            it.save(update_fields=["status", "attempts", "updated_at"])
    return items


def _finish(item, status, *, remote_ref="", error="", request_id="", retry=False):
    item.status = status
    if remote_ref:
        item.remote_ref = remote_ref
    item.last_error = (error or "")[:200]
    item.last_request_id = (request_id or "")[:80]
    if retry:
        if item.attempts >= MAX_ATTEMPTS:
            item.status = UpyaOutboxItem.ST_RECONCILE
        else:
            item.status = UpyaOutboxItem.ST_PENDING
            item.next_attempt_at = timezone.now() + _backoff(item.attempts)
    item.save()


def _save_number(app, field, number):
    from applications.models import FinancingApplication

    FinancingApplication.objects.filter(pk=app.pk).update(**{field: number})
    setattr(app, field, number)


def _client_payload(app) -> dict:
    """Only permitted, required fields. No KYC images, notes or risk data.
    No clientNumber: Upya issues it (C#########)."""
    return {
        "externalId": external_id_for(app),
        "status": "Approved",
        "profile": {
            "firstName": (app.customer_name or "").split(" ")[0],
            "lastName": " ".join((app.customer_name or "").split(" ")[1:]),
        },
        "contact": {"mainMobile": f"+265{app.customer_phone}" if app.customer_phone else ""},
    }


def _contract_payload(app, client_number) -> dict:
    payload = {"clientNumber": client_number, "externalId": external_id_for(app), "origin": "Tenga"}
    deal_number = getattr(getattr(app, "deal", None), "upya_deal_number", "") or ""
    if deal_number:
        payload["dealNumber"] = deal_number
    return payload


def process(item, writer) -> str:
    from .client import UpyaError, UpyaUnavailable
    from .writer import UpyaAmbiguous

    app = item.application
    if not upya_writes_allowed():
        _finish(item, UpyaOutboxItem.ST_HELD, error="Upya writes are disabled")
        item.next_attempt_at = timezone.now() + timedelta(minutes=15)
        item.save(update_fields=["next_attempt_at"])
        return item.status

    if item.operation == UpyaOutboxItem.OP_CREATE_CLIENT:
        ext = external_id_for(app)
        try:
            number = writer.find_client_by_external_id(ext) or writer.create_client(_client_payload(app))
            if not is_upya_client_number(number):
                _finish(item, UpyaOutboxItem.ST_RECONCILE, error="Upya returned an unexpected client number")
                return item.status
            _save_number(app, "upya_client_number", number)
            _finish(item, UpyaOutboxItem.ST_SUCCEEDED, remote_ref=number)
        except UpyaUnavailable as exc:
            # Unknown outcome: next attempt starts with the lookup above.
            _finish(item, item.status, error=str(exc), request_id=exc.request_id, retry=True)
        except UpyaError as exc:
            _finish(item, UpyaOutboxItem.ST_FAILED, error=str(exc), request_id=exc.request_id)
        return item.status

    if item.operation == UpyaOutboxItem.OP_CREATE_CONTRACT:
        client_item = UpyaOutboxItem.objects.filter(
            application=app, operation=UpyaOutboxItem.OP_CREATE_CLIENT,
        ).first()
        if not client_item or client_item.status != UpyaOutboxItem.ST_SUCCEEDED:
            _finish(item, UpyaOutboxItem.ST_PENDING, error="Waiting for client")
            item.next_attempt_at = timezone.now() + timedelta(minutes=1)
            item.save(update_fields=["next_attempt_at"])
            return item.status
        payload = _contract_payload(app, client_item.remote_ref)
        if "dealNumber" not in payload:
            # Upya requires a deal; we never guess one. HQ maps the deal, then it resumes.
            _finish(item, UpyaOutboxItem.ST_HELD, error="This phone deal has no Upya deal number yet")
            item.next_attempt_at = timezone.now() + timedelta(hours=1)
            item.save(update_fields=["next_attempt_at"])
            return item.status
        ext = external_id_for(app)
        try:
            number = writer.find_contract_by_external_id(ext) or writer.create_contract(payload)
            if not is_upya_contract_number(number):
                _finish(item, UpyaOutboxItem.ST_RECONCILE, error="Upya returned an unexpected contract number")
                return item.status
            _save_number(app, "upya_contract_number", number)
            _finish(item, UpyaOutboxItem.ST_SUCCEEDED, remote_ref=number)
        except UpyaAmbiguous as exc:
            _finish(item, UpyaOutboxItem.ST_RECONCILE, error=str(exc), request_id=exc.request_id)
        except UpyaUnavailable as exc:
            _finish(item, item.status, error=str(exc), request_id=exc.request_id, retry=True)
        except UpyaError as exc:
            _finish(item, UpyaOutboxItem.ST_FAILED, error=str(exc), request_id=exc.request_id)
        return item.status

    _finish(item, UpyaOutboxItem.ST_FAILED, error="Unknown operation")
    return item.status


def process_due(writer=None, limit=20) -> dict:
    from .writer import UpyaOnboardingWriter

    writer = writer or UpyaOnboardingWriter()
    results = {}
    for item in _claim_due(timezone.now(), limit):
        status = process(item, writer)
        results[status] = results.get(status, 0) + 1
    return results
