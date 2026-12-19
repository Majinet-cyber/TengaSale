"""Safe, retryable Upya onboarding writes (client → contract).

Only two documented operations are implemented (docs/upya-openapi-v1.yaml):

* ``POST /clients`` and ``POST /contracts``, both with ``externalId`` = our
  stable reference. Before every create, and after a timeout, we search
  ``{"externalId": ...}``; a found record is adopted instead of creating another.
* A contract is sent only when the matched Upya deal charges the same total and
  deposit the customer accepted (linking.terms_problem).

Network calls never run inside a database transaction or row lock. Nothing is
sent unless ``core.operating_mode.upya_writes_allowed()``; demo records are
never enqueued. Approval, signature and activation remain Upya's own steps:
Tenga's decision is never sent as an Upya approval.
"""

from __future__ import annotations

import logging
import random
import threading
from datetime import timedelta

from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from core.contract_numbers import is_upya_client_number, is_upya_contract_number
from core.operating_mode import is_connected, upya_writes_allowed

from .models import UpyaOutboxItem

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 8
IN_FLIGHT_STUCK = timedelta(minutes=10)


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
    send_soon()
    return made


def send_soon() -> bool:
    """Send what is due just after this request commits, without a paid worker. True when something was started."""
    if not upya_writes_allowed():
        return False

    def work():
        try:
            for _ in range(3):  # a new client makes its contract due at once
                if not process_due(limit=10):
                    break
        except Exception:
            logger.exception("upya_outbox_background_crashed")
        finally:
            connection.close()

    transaction.on_commit(lambda: threading.Thread(target=work, name="upya-outbox", daemon=True).start())
    return True


def send_if_due() -> bool:
    """Retry waiting work while people use Tenga (called from pages that show it)."""
    due = UpyaOutboxItem.objects.filter(_due(timezone.now())).exists()
    return due and send_soon()


def _due(now) -> Q:
    """Waiting work, plus work a stopped server left half done. Both are safe: every attempt looks in Upya first."""
    return (Q(status__in=[UpyaOutboxItem.ST_PENDING, UpyaOutboxItem.ST_HELD], next_attempt_at__lte=now)
            | Q(status=UpyaOutboxItem.ST_IN_FLIGHT, updated_at__lte=now - IN_FLIGHT_STUCK))


def _backoff(attempts: int) -> timedelta:
    return timedelta(seconds=min(30 * (2 ** attempts), 3600) + random.uniform(0, 5))


def _claim_due(now, limit):
    with transaction.atomic():
        items = list(
            UpyaOutboxItem.objects.select_for_update(skip_locked=True)
            .filter(_due(now))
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


def _mobile(app) -> str:
    """Nine digits without +265 or the leading zero, or '' when the number is not usable."""
    digits = "".join(ch for ch in str(app.customer_phone or "") if ch.isdigit())
    digits = digits.removeprefix("265") if len(digits) > 9 else digits
    digits = digits.lstrip("0")
    return digits if len(digits) == 9 else ""


def _client_payload(app) -> dict:
    """Only permitted, required fields, named as Upya's create-client endpoint documents them.
    No KYC images, notes or risk data. No clientNumber: Upya issues it."""
    first, _, last = " ".join((app.customer_name or "").split()).partition(" ")
    payload = {
        "externalId": external_id_for(app),
        "status": "Approved",
        "profile": {"firstName": first, "lastName": last},
        "contact": {"countryCode": "+265", "mobile": _mobile(app)},
    }
    if app.gender:
        payload["profile"]["gender"] = app.get_gender_display()
    if app.date_of_birth:
        payload["profile"]["birthday"] = app.date_of_birth.isoformat()
    return payload


def _client_problem(payload) -> str:
    if not payload["profile"]["firstName"] or not payload["profile"]["lastName"]:
        return "Upya needs the customer's first and last name"
    return "" if payload["contact"]["mobile"] else "The customer's phone number is not complete"


def resume_held(**application_filter) -> None:
    """HQ fixed what was holding these contracts: look again now."""
    UpyaOutboxItem.objects.filter(status=UpyaOutboxItem.ST_HELD, operation=UpyaOutboxItem.OP_CREATE_CONTRACT,
                                  **application_filter).update(next_attempt_at=timezone.now())
    send_soon()


def _hold(item, reason, wait=timedelta(hours=1)) -> str:
    item.attempts = max(item.attempts - 1, 0)  # nothing was sent, so it does not count as a try
    _finish(item, UpyaOutboxItem.ST_HELD, error=reason)
    item.next_attempt_at = timezone.now() + wait
    item.save(update_fields=["next_attempt_at"])
    return item.status


def _contract_payload(app, client_number) -> dict:
    payload = {"clientNumber": client_number, "externalId": external_id_for(app), "origin": "Tenga"}
    from .publishing import deal_for

    ready = deal_for(app)
    if ready:
        payload["dealNumber"] = ready.deal_number
        if ready.deal_version:
            payload["dealVersion"] = ready.deal_version  # the exact terms that were checked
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
            number = writer.find_client_by_external_id(ext)
            if not number:
                payload = _client_payload(app)
                problem = _client_problem(payload)
                if problem:
                    return _hold(item, problem)
                number = writer.create_client(payload)
            if not is_upya_client_number(number):
                _finish(item, UpyaOutboxItem.ST_RECONCILE, error="Upya returned an unexpected client number")
                return item.status
            _save_number(app, "upya_client_number", number)
            _finish(item, UpyaOutboxItem.ST_SUCCEEDED, remote_ref=number)
            UpyaOutboxItem.objects.filter(  # the contract was only waiting for this
                application=app, operation=UpyaOutboxItem.OP_CREATE_CONTRACT, status=UpyaOutboxItem.ST_PENDING,
            ).update(next_attempt_at=timezone.now())
        except UpyaAmbiguous as exc:
            _finish(item, UpyaOutboxItem.ST_RECONCILE, error=str(exc), request_id=exc.request_id)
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
            # Upya requires a deal; we never guess one. HQ prepares it, then this resumes.
            return _hold(item, "This phone and plan has no checked Upya deal yet")
        ext = external_id_for(app)
        try:
            number = writer.find_contract_by_external_id(ext)
            if not number:
                from .linking import terms_problem

                problem = terms_problem(app)
                if problem:
                    return _hold(item, problem)
                number = writer.create_contract(payload)
            if not is_upya_contract_number(number):
                _finish(item, UpyaOutboxItem.ST_RECONCILE, error="Upya returned an unexpected contract number")
                return item.status
            _save_number(app, "upya_contract_number", number)
            _finish(item, UpyaOutboxItem.ST_SUCCEEDED, remote_ref=number)
            try:  # read the new contract straight back; a failure here never undoes the create
                from .linking import refresh_application

                if type(writer).__name__ == "UpyaOnboardingWriter":
                    refresh_application(app, force=True)
                    from .models import UpyaContract

                    # Tenga made this one from an approved application, so it needs no separate review.
                    UpyaContract.objects.filter(contract_number=number, review="").update(
                        review=UpyaContract.REVIEW_REAL, reviewed_at=timezone.now())
            except Exception:
                logger.exception("upya_readback_failed application=%s", app.pk)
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
