from __future__ import annotations

import errno as _errno
import hashlib
import hmac
import json
import logging
import re
import secrets
import socket as _socket
import string
from decimal import Decimal, InvalidOperation
from typing import Any

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from portal.models import PaymentTransaction
from portal.services import apply_payment_to_contract, finalize_paid_transaction_commission

from .airtel_client import AirtelClient, AirtelConfig, AirtelConfigurationError
from .mobile_network import PROVIDER_AIRTEL, normalize_malawi_msisdn as normalize_malawi_number
from .models import AirtelCallbackLog, AirtelEnquiryLog, AirtelTransaction
from .callback_diagnostics import candidate_suggestions

logger = logging.getLogger(__name__)

SUCCESS_VALUES = {"TS", "SUCCESS", "SUCCESSFUL", "TRANSACTION SUCCESSFUL"}
PENDING_VALUES = {"TIP", "PENDING", "IN PROGRESS"}
EXPIRED_VALUES = {"TE", "EXPIRED"}
FAILED_VALUES = {"FAILED", "TF", "DECLINED", "REJECTED"}
TERMINAL_FAILURE_STATUSES = {AirtelTransaction.STATUS_FAILED, AirtelTransaction.STATUS_EXPIRED}

# Tri-state callback signature verification outcome. "NOT_CHECKED" (auth disabled)
# is explicitly NOT the same as "VERIFIED" — see AirtelCallbackService.verify_signature.
SIGNATURE_STATE_VERIFIED = "VERIFIED"
SIGNATURE_STATE_NOT_CHECKED = "NOT_CHECKED"
SIGNATURE_STATE_INVALID = "INVALID"
SIGNATURE_STATE_MISSING = "MISSING"

try:
    from urllib3.exceptions import NewConnectionError as _NewConnectionError
    from urllib3.exceptions import ProtocolError as _ProtocolError
except Exception:  # pragma: no cover - urllib3 always ships with requests
    _NewConnectionError = ()
    _ProtocolError = ()

# errno values that *prove* a connection attempt never succeeded (the request
# could not have been transmitted): DNS/connect-time failures.
_PRESEND_ERRNOS = {
    _errno.ECONNREFUSED,   # connection actively refused before any data sent
    _errno.ENETUNREACH,    # network unreachable
    _errno.EHOSTUNREACH,   # no route to host
    _errno.ENETDOWN,       # network is down
}
# errno values that indicate the connection was already established (or whose
# state at send-time cannot be proven) before it failed — the request may
# already have reached Airtel.
_AMBIGUOUS_ERRNOS = {
    _errno.ECONNRESET,     # connection reset by peer, possibly mid-request
    _errno.EPIPE,          # broken pipe — data may already have been written
    _errno.ETIMEDOUT,      # timed out at an indeterminate point
}

# Message substrings are retained only as *diagnostic, non-authoritative*
# evidence for cases where the underlying exception chain does not expose a
# structured type or errno (e.g. some platforms/mocks stringify the failure
# without preserving the original OSError). Per policy, message wording must
# never be the *primary* basis for a definite FAILED classification.
_PROVABLY_PRESEND_ERROR_MARKERS = (
    "failed to establish a new connection",
    "name or service not known",
    "connection refused",
    "nodename nor servname",
    "getaddrinfo failed",
    "no route to host",
    "network is unreachable",
    "temporary failure in name resolution",
)
_AMBIGUOUS_TRANSPORT_ERROR_MARKERS = (
    "connection aborted",
    "remote end closed",
    "connection reset",
    "broken pipe",
    "connection broken",
    "proxyerror",
    "tunnel connection failed",
    "sslerror",
    "ssl: ",
    "certificate_verify_failed",
    "handshake",
)


def _walk_exception_chain(exc: Exception):
    """Yield exc and every wrapped exception (cause/context/urllib3 .reason/.args),
    de-duplicated, so nested requests -> urllib3 -> socket errors are all visible."""
    seen_ids: set[int] = set()
    frontier = [exc]
    while frontier:
        node = frontier.pop(0)
        if node is None or id(node) in seen_ids:
            continue
        seen_ids.add(id(node))
        yield node
        for attr in ("__cause__", "__context__", "reason"):
            nested = getattr(node, attr, None)
            if isinstance(nested, BaseException):
                frontier.append(nested)
        for arg in getattr(node, "args", ()) or ():
            if isinstance(arg, BaseException):
                frontier.append(arg)


def classify_connection_error(exc: Exception) -> bool:
    """Return True only if `exc` provably occurred before any bytes were sent to
    Airtel (e.g. DNS failure, connection refused). Return False for anything else,
    including cases we cannot prove — an uncertain outcome must never be treated
    as a definite non-delivery for a financial transaction.

    Classification order (structured evidence first, message text only as a
    last-resort diagnostic fallback):
      1. socket.gaierror anywhere in the chain -> DNS resolution failure -> True.
      2. A deterministic pre-send errno (ECONNREFUSED/ENETUNREACH/EHOSTUNREACH/
         ENETDOWN) -> True. An ambiguous errno (ECONNRESET/EPIPE/ETIMEDOUT) ->
         False, and short-circuits before any message-text fallback.
      3. ConnectionRefusedError type anywhere in the chain -> True.
      4. ConnectionResetError / BrokenPipeError type -> False.
      5. urllib3.exceptions.NewConnectionError (raised only when the TCP
         connection itself could not be created) -> True.
      6. urllib3.exceptions.ProtocolError (raised once a connection existed) ->
         False.
      7. Message-text markers -> lowest-priority diagnostic fallback only.
      8. Anything else -> False (uncertain defaults to "not provably failed").
    """
    nodes = list(_walk_exception_chain(exc))

    for node in nodes:
        if isinstance(node, _socket.gaierror):
            return True

    for node in nodes:
        node_errno = getattr(node, "errno", None)
        if node_errno in _AMBIGUOUS_ERRNOS:
            return False
        if node_errno in _PRESEND_ERRNOS:
            return True

    for node in nodes:
        if isinstance(node, ConnectionResetError) or isinstance(node, BrokenPipeError):
            return False
    for node in nodes:
        if isinstance(node, ConnectionRefusedError):
            return True

    if _NewConnectionError and any(isinstance(node, _NewConnectionError) for node in nodes):
        return True
    if _ProtocolError and any(isinstance(node, _ProtocolError) for node in nodes):
        return False

    # Diagnostic-only fallback: no structured proof was available (common in
    # tests/mocks that construct a bare requests.ConnectionError("...") string
    # without a real underlying OSError/urllib3 exception chain).
    text = " ".join(f"{node} {node.__class__.__name__}" for node in nodes).lower()
    if any(marker in text for marker in _AMBIGUOUS_TRANSPORT_ERROR_MARKERS):
        return False
    if any(marker in text for marker in _PROVABLY_PRESEND_ERROR_MARKERS):
        return True
    # Default to ambiguous: we cannot prove non-delivery, and for a financial
    # integration the safe assumption is "unknown", not "definitely failed".
    return False


def normalize_airtel_status(value: Any) -> str:
    status = re.sub(r"[^A-Z0-9]+", " ", str(value or "").strip().upper()).strip()
    if status in SUCCESS_VALUES:
        return AirtelTransaction.STATUS_SUCCESS
    if status in PENDING_VALUES:
        return AirtelTransaction.STATUS_PENDING
    if status in EXPIRED_VALUES:
        return AirtelTransaction.STATUS_EXPIRED
    if status in FAILED_VALUES:
        return AirtelTransaction.STATUS_FAILED
    return AirtelTransaction.STATUS_UNKNOWN


def normalize_malawi_msisdn(value: str) -> str:
    normalized = normalize_malawi_number(value)
    if not normalized.valid or normalized.provider != PROVIDER_AIRTEL:
        raise ValueError("Enter a valid Malawi mobile money number.")
    return normalized.international


def mask_msisdn(value: str) -> str:
    try:
        normalized = normalize_malawi_msisdn(value)
    except ValueError:
        return "***"
    return f"{normalized[:6]}***{normalized[-4:]}"


def _airtel_api_msisdn(value: str) -> str:
    # Airtel Malawi collections expect the national nine-digit number.
    return normalize_malawi_msisdn(value)[-9:]


def _allowed_test_msisdns(config: AirtelConfig) -> set[str]:
    normalized = set()
    for value in config.allowed_test_msisdns:
        try:
            normalized.add(normalize_malawi_msisdn(value))
        except ValueError:
            continue
    return normalized


def generate_airtel_reference() -> str:
    chars = string.ascii_uppercase + string.digits
    for _ in range(100):
        suffix = "".join(secrets.choice(chars) for _ in range(8))
        ref = f"TENGAAIRTEL{timezone.now().strftime('%Y%m%d')}{suffix}"
        if not AirtelTransaction.objects.filter(internal_reference=ref).exists():
            return ref
    return f"TENGAAIRTEL{secrets.token_hex(12).upper()}"[:64]


def _extract_nested(data: Any, *paths: str) -> Any:
    for path in paths:
        current = data
        for part in path.split("."):
            if not isinstance(current, dict) or part not in current:
                current = None
                break
            current = current[part]
        if current not in (None, ""):
            return current
    return None


def _canonical_callback_payload(data: dict[str, Any]) -> bytes:
    payload = dict(data)
    payload.pop("hash", None)
    payload.pop("Hash", None)
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def parse_airtel_callback_body(raw_body: bytes):
    return json.loads(raw_body.decode("utf-8")) if raw_body else {}


def _collect_reference_values(data: dict[str, Any]) -> set[str]:
    values = set()
    names = {
        "internal_reference",
        "reference",
        "reference_id",
        "airtel_money_id",
        "airtel_transaction_id",
        "transaction_id",
        "id",
        "tx_ref",
    }

    def walk(obj: Any):
        if isinstance(obj, dict):
            for key, value in obj.items():
                lower = str(key).lower()
                if lower in names and value not in (None, ""):
                    values.add(str(value))
                walk(value)
        elif isinstance(obj, list):
            for item in obj:
                walk(item)

    walk(data)
    return values


def extract_airtel_status(data: dict[str, Any]) -> str:
    value = _extract_nested(
        data,
        "data.transaction.status_code",
        "data.transaction.status",
        "transaction.status_code",
        "transaction.status",
        "status.status",
        "status.code",
        "status",
    )
    message = _extract_nested(data, "data.transaction.message", "transaction.message", "status.message", "message")
    normalized = normalize_airtel_status(value)
    if normalized == AirtelTransaction.STATUS_UNKNOWN and message:
        normalized = normalize_airtel_status(message)
    return normalized


def extract_airtel_references(data: dict[str, Any]) -> dict[str, str]:
    return {
        "provider_reference": str(_extract_nested(data, "data.transaction.provider_reference", "transaction.provider_reference", "data.transaction.transaction_reference", "transaction.transaction_reference") or ""),
        "airtel_money_id": str(_extract_nested(data, "data.transaction.airtel_money_id", "transaction.airtel_money_id") or ""),
        "airtel_transaction_id": str(_extract_nested(data, "data.transaction.airtel_transaction_id", "transaction.airtel_transaction_id", "data.transaction.provider_transaction_id", "transaction.provider_transaction_id") or ""),
        "airtel_reference_id": str(_extract_nested(data, "data.transaction.reference_id", "transaction.reference_id", "reference_id") or ""),
    }


def get_confirmed_enquiry_reference(airtel_tx: AirtelTransaction) -> str:
    """Return the single value that may safely be used for display, receipts, or
    an Airtel transaction enquiry — the central, single-source-of-truth helper
    required for every enquiry candidate in the codebase.

    A value is only ever returned when *all three* safety conditions hold:
      1. It was written by store_confirmed_provider_references() from an
         explicitly provider-owned response/callback field (airtel_money_id,
         airtel_transaction_id, provider_reference, or airtel_reference_id) —
         never a merchant-echoed value.
      2. airtel_tx.provider_id_confirmed is True for this transaction (i.e.
         Airtel itself returned the value; it is not merely present because a
         field was seeded with our own merchant reference at initiation).
      3. The value is not equal to TengaSale's own internal_reference — a
         provider must never be trusted merely for echoing back what we sent.

    airtel_reference_id receives no looser treatment than the other three
    fields: TengaSale's own AIRTEL_OPERATIONS.md documents that
    provider_reference, airtel_transaction_id, airtel_reference_id, and
    airtel_money_id are "populated only from explicit provider-owned response
    fields" — there is no basis for treating airtel_reference_id as always
    provider-owned regardless of confirmation state.
    """
    if not airtel_tx.provider_id_confirmed:
        return ""
    for value in (
        airtel_tx.airtel_money_id,
        airtel_tx.airtel_transaction_id,
        airtel_tx.provider_reference,
        airtel_tx.airtel_reference_id,
    ):
        if value and value != airtel_tx.internal_reference:
            return value
    return ""


# Backward-compatible alias: existing callers (receipts, admin, management
# commands) that ask for "the confirmed provider reference" get exactly the
# same value and the same safety guarantees as the enquiry helper.
confirmed_provider_reference = get_confirmed_enquiry_reference


def store_confirmed_provider_references(airtel_tx: AirtelTransaction, data: dict[str, Any]) -> list[str]:
    """Store only identifiers returned in explicitly provider-owned fields."""
    refs = extract_airtel_references(data)
    changed = []
    sources = []
    for field, value in refs.items():
        if value and value != airtel_tx.internal_reference:
            setattr(airtel_tx, field, value)
            changed.append(field)
            sources.append(field)
    if sources:
        airtel_tx.provider_id_confirmed = True
        airtel_tx.provider_identifier_source = ",".join(sources)
        changed.extend(["provider_id_confirmed", "provider_identifier_source"])
    return changed


def extract_airtel_amount(data: dict[str, Any]) -> Decimal | None:
    value = _extract_nested(
        data,
        "data.transaction.amount",
        "data.transaction.transaction_amount",
        "transaction.amount",
        "transaction.transaction_amount",
        "amount",
    )
    if value in (None, ""):
        message = str(_extract_nested(data, "data.transaction.message", "transaction.message", "message") or "")
        match = re.search(r"(?i)\bMWK\s*([0-9][0-9,]*(?:\.\d+)?)", message)
        if match:
            value = match.group(1).replace(",", "")
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value).replace(",", "")).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None


def extract_airtel_subscriber(data: dict[str, Any]) -> str:
    value = _extract_nested(data, "data.transaction.subscriber", "transaction.subscriber", "data.transaction.msisdn", "transaction.msisdn", "subscriber", "msisdn")
    if value:
        digits = re.sub(r"\D", "", str(value))
        return digits[-9:] if len(digits) >= 9 else ""
    message = str(_extract_nested(data, "data.transaction.message", "transaction.message", "message") or "")
    matches = re.findall(r"(?<!\d)(?:\+?265|0)?([89]\d{8})(?!\d)", message)
    return matches[-1] if matches else ""


def extract_payload_transaction_id(data: dict[str, Any]) -> str:
    return str(_extract_nested(data, "data.transaction.id", "transaction.id") or "")


class AirtelCollectionService:
    def __init__(self, client: AirtelClient | None = None):
        self.client = client or AirtelClient()

    @transaction.atomic
    def initiate_collection_payment(
        self, msisdn, amount, purpose, contract=None, customer=None,
        idempotency_key=None, retry_of_reference=None, payer_reference=None,
    ) -> AirtelTransaction:
        logger.info("airtel_initiation_started contract_id=%s environment=%s", getattr(contract, "pk", None), self.client.config.environment)
        self.client.config.assert_production_allowed()
        try:
            amount = Decimal(str(amount)).quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError):
            raise ValueError("Enter a valid MWK amount.")
        if amount <= 0:
            raise ValueError("Amount must be greater than zero.")

        purpose = str(purpose or AirtelTransaction.PURPOSE_TEST).upper()
        valid_purposes = {choice[0] for choice in AirtelTransaction.PURPOSE_CHOICES}
        if purpose not in valid_purposes:
            raise ValueError("Unsupported Airtel payment purpose.")

        normalized_msisdn = normalize_malawi_msisdn(msisdn)
        idempotency_key = str(idempotency_key or "").strip()[:120] or None
        if idempotency_key:
            existing = AirtelTransaction.objects.filter(idempotency_key=idempotency_key).first()
            if existing:
                return existing

        # Explicit customer-action identity only: a retry is linked to its parent
        # attempt only when the caller (a "Retry payment" action tied to a specific
        # expired/failed attempt reference) explicitly names that attempt. We never
        # infer a retry chain merely because two transactions share a contract,
        # purpose, phone number, or amount — that would incorrectly merge two
        # unrelated legitimate installments into the same chain.
        retry_parent = None
        retry_of_reference = str(retry_of_reference or "").strip() or None
        if retry_of_reference:
            retry_parent = AirtelTransaction.objects.select_for_update().filter(
                internal_reference=retry_of_reference,
            ).first()
            if retry_parent is None:
                raise ValueError("The payment attempt you are retrying could not be found.")
            if contract is not None and retry_parent.contract_id != getattr(contract, "pk", None):
                raise ValueError("That payment attempt does not belong to this contract.")
            if not retry_parent.may_retry():
                raise ValueError("That payment attempt cannot be retried right now.")

        if contract is not None:
            contract = contract.__class__.objects.select_for_update().get(pk=contract.pk)
            remaining = contract.deposit_remaining if purpose == AirtelTransaction.PURPOSE_DEPOSIT else contract.remaining_amount
            if remaining <= Decimal("0"):
                raise ValueError("Contract fully paid. No payment is currently required.")
            blocked_statuses = {
                "cancelled",
                "repossession_pending",
                "repossessed",
                "ready_for_resale",
                "resold",
                "written_off",
                "legally_closed",
            }
            if contract.status in blocked_statuses:
                raise ValueError("This contract cannot currently accept payments.")
            if amount > remaining:
                raise ValueError(f"Payment amount exceeds the outstanding balance of MWK {remaining}.")
            from datetime import timedelta
            expiry_minutes = int(getattr(settings, "AIRTEL_PENDING_EXPIRY_MINUTES", 15))
            freshness_cutoff = timezone.now() - timedelta(minutes=expiry_minutes)
            if retry_parent is None:
                # Only ever short-circuit to an *existing* attempt when it is
                # unambiguously the same customer action: still active (not stale)
                # and for the exact same amount. This is double-submit protection
                # (e.g. an impatient second click of "Pay") — it reuses the same
                # object rather than creating a second one, so no retry chain is
                # ever fabricated by it. Two attempts of a different amount, or an
                # attempt made after the first has gone stale, always create an
                # independent record with no retry_of link.
                active_pool = AirtelTransaction.objects.select_for_update().filter(
                    contract=contract,
                    direction=AirtelTransaction.DIRECTION_COLLECTION,
                    status__in=[AirtelTransaction.STATUS_INITIATED, AirtelTransaction.STATUS_PENDING],
                    processed_success_at__isnull=True,
                    purpose=purpose,
                )
                duplicate = active_pool.filter(amount=amount, created_at__gte=freshness_cutoff).order_by("-created_at").first()
                if duplicate:
                    return duplicate
        if not self.client.config.collections_enabled:
            raise ValueError("Airtel collections are disabled by configuration.")
        if self.client.config.environment == "staging":
            try:
                max_amount = Decimal(str(self.client.config.test_max_amount)).quantize(Decimal("0.01"))
                min_amount = Decimal(str(self.client.config.test_min_amount)).quantize(Decimal("0.01"))
            except (InvalidOperation, ValueError):
                raise AirtelConfigurationError("Airtel staging test amount limits must be valid MWK amounts.")
            if amount < min_amount:
                raise ValueError(f"Airtel staging payments must be at least MWK {min_amount:,.0f}.")
            if amount > max_amount:
                raise ValueError(f"Staging Airtel collections are limited to MWK {max_amount}.")
            allowed = _allowed_test_msisdns(self.client.config)
            if not allowed:
                raise ValueError("Airtel staging test MSISDN allowlist is not configured.")
            if normalized_msisdn not in allowed:
                raise ValueError("Airtel staging test MSISDN is not allowlisted.")

        internal_reference = generate_airtel_reference()
        # The Airtel "reference" field normally carries our own reference. For a
        # payment that Upya must allocate, it carries the customer's Upya account
        # reference instead -- but only once the field Upya reads has been
        # confirmed and configured (UPYA_AIRTEL_REFERENCE_FIELD=reference).
        # transaction.id stays our internal reference, so callback and enquiry
        # matching are unchanged.
        airtel_reference_value = internal_reference
        if payer_reference:
            if getattr(settings, "UPYA_AIRTEL_REFERENCE_FIELD", "") != "reference":
                raise ValueError("The Airtel field Upya reads the account reference from is not confirmed.")
            airtel_reference_value = str(payer_reference).strip()[:64]
        payload = {
            "reference": airtel_reference_value,
            "subscriber": {
                "country": self.client.config.country,
                "currency": self.client.config.currency,
                "msisdn": _airtel_api_msisdn(normalized_msisdn),
            },
            "transaction": {
                "amount": str(amount),
                "country": self.client.config.country,
                "currency": self.client.config.currency,
                "id": internal_reference,
            },
        }

        airtel_tx = AirtelTransaction.objects.create(
            internal_reference=internal_reference,
            environment=self.client.config.environment,
            customer_msisdn=normalized_msisdn,
            amount=amount,
            currency=self.client.config.currency,
            purpose=purpose,
            direction=AirtelTransaction.DIRECTION_COLLECTION,
            status=AirtelTransaction.STATUS_INITIATED,
            idempotency_key=idempotency_key,
            raw_request=payload,
            contract=contract,
            customer=customer,
            retry_of=retry_parent,
        )
        if retry_parent is not None:
            # The customer explicitly retried this specific attempt: expire it and
            # cascade to its linked PaymentTransaction so it does not remain stuck
            # PENDING. This is the only path that creates a retry_of link.
            retry_parent.expire_for_retry(
                new_attempt=airtel_tx,
                reason=(
                    f"Explicitly retried by the customer via new attempt {internal_reference}; "
                    "the original attempt is superseded."
                ),
            )
            logger.info(
                "airtel_attempt_explicitly_retried old_reference=%s new_reference=%s contract_id=%s purpose=%s",
                retry_parent.internal_reference,
                internal_reference,
                getattr(contract, "pk", None),
                purpose,
            )
        if contract is not None:
            payment_type = (
                PaymentTransaction.TYPE_DEPOSIT
                if purpose == AirtelTransaction.PURPOSE_DEPOSIT
                else PaymentTransaction.TYPE_REPAYMENT
            )
            portal_tx = PaymentTransaction.objects.create(
                payment_contract=contract,
                provider=PaymentTransaction.PROVIDER_AIRTEL,
                payment_type=payment_type,
                amount=amount,
                commissionable_amount=Decimal("0") if payment_type == PaymentTransaction.TYPE_DEPOSIT else amount,
                currency=self.client.config.currency,
                phone=normalized_msisdn,
                network=PaymentTransaction.NETWORK_AIRTEL,
                balance_before=contract.deposit_remaining if payment_type == PaymentTransaction.TYPE_DEPOSIT else contract.remaining_amount,
                status=PaymentTransaction.STATUS_PENDING,
                raw_request=payload,
                initiated_at=timezone.now(),
            )
            airtel_tx.payment_transaction = portal_tx
            airtel_tx.save(update_fields=["payment_transaction", "updated_at"])

        if self.client.config.dry_run:
            airtel_tx.status = AirtelTransaction.STATUS_DRY_RUN
            airtel_tx.raw_response = {
                "dry_run": True,
                "message": "AIRTEL_DRY_RUN is enabled; request was validated and not sent to Airtel.",
            }
            airtel_tx.initiation_response = airtel_tx.raw_response
            airtel_tx.save(update_fields=["status", "raw_response", "initiation_response", "updated_at"])
            logger.info(
                "Airtel dry-run collection created ref=%s msisdn=%s amount=%s",
                internal_reference,
                mask_msisdn(normalized_msisdn),
                amount,
            )
            return airtel_tx

        if not self.client.is_configured_for_api_calls:
            airtel_tx.status = AirtelTransaction.STATUS_PENDING
            airtel_tx.raw_response = {
                "local_only": True,
                "message": "AIRTEL_AUTH_TOKEN is not configured; transaction was created locally.",
            }
            airtel_tx.initiation_response = airtel_tx.raw_response
            airtel_tx.save(update_fields=["status", "raw_response", "initiation_response", "updated_at"])
            return airtel_tx

        try:
            response = self.client.post(self.client.config.collection_path, payload)
        except Exception as exc:
            exc_name = exc.__class__.__name__
            logger.warning("Airtel collection API failed for %s: %s", internal_reference, exc_name)
            # Distinguish transport/timeout ambiguity from definite local failures.
            # A read timeout means the request may have been transmitted; ambiguous.
            # A connection error is only a definite non-delivery when we can prove
            # it happened before any bytes were sent (see classify_connection_error).
            # Any outcome we cannot prove is treated as INITIATION_UNKNOWN and routed
            # to reconciliation — never silently downgraded to ordinary PENDING, and
            # never assumed to be a safe-to-retry FAILED without positive proof.
            import requests as _requests
            if isinstance(exc, _requests.Timeout):
                new_status = AirtelTransaction.STATUS_UNKNOWN
                failure_note = (
                    f"Network timeout ({exc_name}); the request may have reached Airtel. "
                    "Do not re-submit without operator review — reconciliation required."
                )
                new_reconciliation = True
                portal_status = PaymentTransaction.STATUS_PROCESSING
            elif isinstance(exc, _requests.ConnectionError) and classify_connection_error(exc):
                # Provably occurred before any bytes were sent (DNS/connect-time
                # failure) — a definite, non-ambiguous local failure.
                new_status = AirtelTransaction.STATUS_FAILED
                failure_note = (
                    f"Network connection error ({exc_name}); the request could not be "
                    "delivered to Airtel (connection could not be established)."
                )
                new_reconciliation = False
                portal_status = PaymentTransaction.STATUS_FAILED
            else:
                # Timeout aside, this covers ConnectionError cases we cannot prove were
                # pre-send (e.g. connection reset mid-request) and any other transport
                # or unexpected error — all ambiguous, all require reconciliation.
                new_status = AirtelTransaction.STATUS_UNKNOWN
                failure_note = (
                    f"Ambiguous network error ({exc_name}) during collection initiation; "
                    "it cannot be proven whether Airtel received the request. "
                    "Reconciliation required; do not re-submit without review."
                )
                new_reconciliation = True
                portal_status = PaymentTransaction.STATUS_PROCESSING
            airtel_tx.status = new_status
            airtel_tx.failure_reason = failure_note
            airtel_tx.raw_response = {"error": exc_name, "note": failure_note}
            airtel_tx.initiation_response = airtel_tx.raw_response
            airtel_tx.reconciliation_required = new_reconciliation
            airtel_tx.save(update_fields=["status", "failure_reason", "raw_response", "initiation_response", "reconciliation_required", "updated_at"])
            if airtel_tx.payment_transaction:
                # Only a definite FAILED airtel_tx may downgrade the portal transaction
                # to FAILED. An ambiguous/UNKNOWN outcome must not encourage an unsafe
                # retry by looking identical to a normal failure — it moves to
                # external_processing (awaiting reconciliation) instead.
                airtel_tx.payment_transaction.status = portal_status
                airtel_tx.payment_transaction.save(update_fields=["status", "updated_at"])
            return airtel_tx

        body = response.get("body", {})
        airtel_tx.raw_response = response
        airtel_tx.initiation_response = response
        airtel_tx.initiation_http_status = response.get("http_status")
        airtel_tx.status = extract_airtel_status(body) if isinstance(body, dict) else AirtelTransaction.STATUS_UNKNOWN
        business_code = _extract_nested(body, "status.code", "data.status.code") if isinstance(body, dict) else None
        business_message = str(_extract_nested(body, "status.message", "message") or "") if isinstance(body, dict) else ""
        business_failed = not response.get("ok")
        try:
            business_failed = business_failed or int(str(business_code)) >= 400
        except (TypeError, ValueError):
            pass
        if business_failed:
            airtel_tx.status = AirtelTransaction.STATUS_FAILED
            airtel_tx.failure_reason = "Airtel Money could not process this payment request."
            if "agent" in business_message.lower() or "merchant" in business_message.lower():
                airtel_tx.processing_note = "Provider configuration error reported during collection initiation."
            logger.warning("airtel_initiation_rejected internal_reference=%s environment=%s", internal_reference, airtel_tx.environment)
        if airtel_tx.status == AirtelTransaction.STATUS_UNKNOWN:
            airtel_tx.status = AirtelTransaction.STATUS_PENDING
        if airtel_tx.status == AirtelTransaction.STATUS_SUCCESS:
            airtel_tx.status = AirtelTransaction.STATUS_PENDING
            airtel_tx.processing_note = "Collection request accepted; awaiting callback or enquiry confirmation."
        if not business_failed:
            airtel_tx.initiation_accepted_at = timezone.now()
            if not airtel_tx.processing_note:
                airtel_tx.processing_note = "Collection request accepted; awaiting customer confirmation."
        if isinstance(body, dict):
            store_confirmed_provider_references(airtel_tx, body)
        airtel_tx.save()
        if not business_failed:
            logger.info("airtel_initiation_accepted internal_reference=%s contract_id=%s environment=%s", internal_reference, airtel_tx.contract_id, airtel_tx.environment)
        if airtel_tx.status == AirtelTransaction.STATUS_FAILED and airtel_tx.payment_transaction:
            airtel_tx.payment_transaction.status = PaymentTransaction.STATUS_FAILED
            airtel_tx.payment_transaction.save(update_fields=["status", "updated_at"])
        return airtel_tx


class AirtelTransactionEnquiryService:
    def __init__(self, client: AirtelClient | None = None):
        self.client = client or AirtelClient()

    @transaction.atomic
    def enquire(self, internal_reference: str) -> AirtelTransaction:
        logger.info("airtel_enquiry_started internal_reference=%s", internal_reference)
        airtel_tx = AirtelTransaction.objects.select_for_update().get(internal_reference=internal_reference)
        min_interval = int(getattr(settings, "AIRTEL_ENQUIRY_MIN_INTERVAL_SECONDS", 30))
        max_attempts = int(getattr(settings, "AIRTEL_ENQUIRY_MAX_ATTEMPTS", 20))
        if airtel_tx.enquiry_attempt_count >= max_attempts:
            airtel_tx.reconciliation_required = True
            airtel_tx.last_enquiry_error = "Enquiry attempt limit reached; operator review required."
            airtel_tx.save(update_fields=["reconciliation_required", "last_enquiry_error", "updated_at"])
            AirtelEnquiryLog.objects.create(transaction=airtel_tx, provider_status=AirtelTransaction.STATUS_UNKNOWN, error_class="AttemptLimit", error_message=airtel_tx.last_enquiry_error)
            return airtel_tx
        if airtel_tx.last_enquiry_at and (timezone.now() - airtel_tx.last_enquiry_at).total_seconds() < min_interval:
            AirtelEnquiryLog.objects.create(transaction=airtel_tx, provider_status=AirtelTransaction.STATUS_UNKNOWN, error_class="Throttled", error_message="Enquiry skipped by minimum interval protection.")
            return airtel_tx
        airtel_tx.last_enquiry_at = timezone.now()
        airtel_tx.enquiry_attempt_count += 1
        if not self.client.is_configured_for_api_calls:
            airtel_tx.last_enquiry_error = "Airtel API credentials are not configured."
            airtel_tx.save(update_fields=["last_enquiry_at", "enquiry_attempt_count", "last_enquiry_error", "updated_at"])
            AirtelEnquiryLog.objects.create(transaction=airtel_tx, error_class="ConfigurationError", error_message=airtel_tx.last_enquiry_error)
            return airtel_tx
        # The only sanctioned source of an enquiry-safe identifier — every
        # candidate must be an explicitly provider-owned, confirmed value that
        # is not merely our own internal_reference echoed back.
        reference = get_confirmed_enquiry_reference(airtel_tx)
        if not reference and bool(getattr(settings, "AIRTEL_ALLOW_MERCHANT_REFERENCE_ENQUIRY", getattr(settings, "AIRTEL_ENQUIRY_SUPPORTS_MERCHANT_REFERENCE", False))):
            # Explicit, administrator-configured exception: some Airtel
            # collections deployments accept enquiry by the same merchant
            # transaction ID (X-Reference-Id) that was submitted at initiation.
            # This is not a "confirmed provider identifier" — it is a distinct,
            # opt-in fallback that only takes effect when an operator has
            # verified this behaviour against Airtel's own sandbox/production
            # API for this merchant configuration.
            reference = airtel_tx.internal_reference
        if not reference:
            airtel_tx.last_enquiry_status = AirtelTransaction.STATUS_UNKNOWN
            airtel_tx.last_enquiry_error = "No confirmed provider identifier is available for enquiry."
            airtel_tx.reconciliation_required = True
            airtel_tx.processing_note = "Provider enquiry unavailable; existing status preserved."
            airtel_tx.save()
            AirtelEnquiryLog.objects.create(transaction=airtel_tx, provider_status=AirtelTransaction.STATUS_UNKNOWN, error_class="MissingProviderIdentifier", error_message=airtel_tx.last_enquiry_error)
            return airtel_tx
        path = self.client.config.enquiry_path_template.format(reference=reference)
        airtel_tx.last_enquiry_reference = reference
        airtel_tx.last_enquiry_path = path
        try:
            response = self.client.get(path)
        except Exception as exc:
            airtel_tx.last_enquiry_error = f"{exc.__class__.__name__}: {exc}"[:1000]
            airtel_tx.reconciliation_required = True
            airtel_tx.save()
            AirtelEnquiryLog.objects.create(transaction=airtel_tx, reference=reference, path=path, error_class=exc.__class__.__name__, error_message=str(exc)[:1000])
            logger.exception("enquiry_failed internal_reference=%s", airtel_tx.internal_reference)
            return airtel_tx
        body = response.get("body", {})
        airtel_tx.last_enquiry_response = response
        airtel_tx.last_enquiry_http_status = response.get("http_status")
        enquiry_status = AirtelTransaction.STATUS_UNKNOWN
        if isinstance(body, dict):
            enquiry_status = extract_airtel_status(body)
            airtel_tx.last_enquiry_status = enquiry_status
            airtel_tx.last_enquiry_error = "" if enquiry_status != AirtelTransaction.STATUS_UNKNOWN else str(_extract_nested(body, "status.message", "message") or "Unrecognised provider status")[:1000]
            store_confirmed_provider_references(airtel_tx, body)
            if enquiry_status != AirtelTransaction.STATUS_UNKNOWN:
                airtel_tx.status = enquiry_status
            else:
                airtel_tx.reconciliation_required = True
                airtel_tx.processing_note = "Provider enquiry returned no recognised status; existing status preserved."
        airtel_tx.save()
        AirtelEnquiryLog.objects.create(transaction=airtel_tx, reference=reference, path=path, http_status=response.get("http_status"), provider_status=enquiry_status, response=response)
        logger.info("airtel_enquiry_completed internal_reference=%s outcome=%s", airtel_tx.internal_reference, airtel_tx.last_enquiry_status)
        if airtel_tx.last_enquiry_status == AirtelTransaction.STATUS_SUCCESS:
            AirtelCallbackService().apply_success(airtel_tx)
            airtel_tx.refresh_from_db()
            airtel_tx.reconciliation_required = False
            airtel_tx.reconciliation_completed_at = timezone.now()
            airtel_tx.processing_note = "Final success confirmed by reconciliation enquiry."
            airtel_tx.save(update_fields=["reconciliation_required", "reconciliation_completed_at", "processing_note", "updated_at"])
        return airtel_tx


class AirtelCallbackService:
    signature_headers = (
        "X-Airtel-Signature",
        "X-Signature",
        "Signature",
        "X-Callback-Signature",
        "Hash",
        "X-Hash",
    )

    def __init__(self, config: AirtelConfig | None = None):
        self.config = config or AirtelConfig.from_settings()

    def verify_signature(self, raw_body: bytes, headers: dict[str, str], parsed: dict[str, Any] | None = None) -> tuple[str, bool]:
        """Return (state, signature_found).

        state is one of SIGNATURE_STATE_VERIFIED / NOT_CHECKED / INVALID / MISSING.
        NOT_CHECKED (authentication disabled) is explicitly NOT the same as VERIFIED —
        callers must never treat NOT_CHECKED as a verified signature.
        """
        if not self.config.callback_auth_enabled:
            return SIGNATURE_STATE_NOT_CHECKED, False
        provided = ""
        lower_headers = {str(k).lower(): str(v).strip() for k, v in headers.items()}
        for name in self.signature_headers:
            provided = lower_headers.get(name.lower(), "")
            if provided:
                break
        if not provided and isinstance(parsed, dict):
            provided = str(parsed.get("hash") or parsed.get("Hash") or "").strip()
        if not provided or not self.config.callback_hash_key:
            return SIGNATURE_STATE_MISSING, False

        raw_digest = hmac.new(self.config.callback_hash_key.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        if hmac.compare_digest(provided.lower(), raw_digest.lower()):
            return SIGNATURE_STATE_VERIFIED, True

        if isinstance(parsed, dict):
            canonical_digest = hmac.new(
                self.config.callback_hash_key.encode("utf-8"),
                _canonical_callback_payload(parsed),
                hashlib.sha256,
            ).hexdigest()
            if hmac.compare_digest(provided.lower(), canonical_digest.lower()):
                return SIGNATURE_STATE_VERIFIED, True
        return SIGNATURE_STATE_INVALID, True

    def handle_callback(self, raw_body: bytes, headers: dict[str, str], *, evidence_log: AirtelCallbackLog) -> tuple[AirtelCallbackLog, bool, int]:
        max_bytes = int(getattr(settings, "AIRTEL_CALLBACK_MAX_BYTES", 65536))
        log = evidence_log
        logger.info("airtel_callback_received body_size=%s", len(raw_body or b""))
        if len(raw_body or b"") > max_bytes:
            log.processing_error="Airtel callback body exceeds configured size limit."
            log.processing_state="INVALID_PAYLOAD"
            log.save(update_fields=["processing_error", "processing_state"])
            return log, False, 413

        try:
            parsed = parse_airtel_callback_body(raw_body)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            log.processing_error=f"Invalid JSON: {exc}"
            log.processing_state="INVALID_PAYLOAD"; log.error_class=exc.__class__.__name__
            log.save(update_fields=["processing_error", "processing_state", "error_class"])
            return log, False, 400

        if not isinstance(parsed, dict) or not isinstance(_extract_nested(parsed, "data.transaction", "transaction"), dict):
            log.parsed_body=parsed if isinstance(parsed, dict) else None
            log.processing_error="Missing Airtel transaction object."; log.processing_state="INVALID_PAYLOAD"
            log.save(update_fields=["parsed_body", "processing_error", "processing_state"])
            return log, False, 400

        signature_state, signature_found = self.verify_signature(raw_body, headers, parsed)
        signature_valid = signature_state == SIGNATURE_STATE_VERIFIED
        log.parsed_body=parsed
        log.signature_valid=signature_valid
        log.signature_present=signature_found
        log.signature_validation_result=signature_state
        log.candidate_identifiers=sorted(_collect_reference_values(parsed))
        log.extracted_status=extract_airtel_status(parsed)
        log.extracted_amount=extract_airtel_amount(parsed)
        log.extracted_subscriber=extract_airtel_subscriber(parsed)
        log.extracted_provider_identifiers=extract_airtel_references(parsed)
        log.extracted_airtel_money_id=log.extracted_provider_identifiers.get("airtel_money_id","")[:120]
        log.extracted_provider_identifiers["payload_transaction_id"]=extract_payload_transaction_id(parsed)
        log.provider_transaction_id=extract_payload_transaction_id(parsed)[:120]
        log.save(update_fields=["parsed_body", "signature_valid", "signature_present", "signature_validation_result", "candidate_identifiers", "extracted_status", "extracted_amount", "extracted_subscriber", "extracted_airtel_money_id", "extracted_provider_identifiers", "provider_transaction_id"])

        if self.config.callback_auth_enabled and not signature_valid:
            log.processing_error = "Invalid or missing Airtel callback signature."
            log.processing_state = "AUTH_FAILED"
            if not signature_found:
                log.processing_error = "Missing Airtel callback signature."
            log.save(update_fields=["processing_error", "processing_state"])
            return log, True, 401

        airtel_tx, match = self.find_transaction_match(parsed)
        if not airtel_tx:
            log.processing_error = match.get("error", "No matching Airtel transaction found.")
            log.processing_state = "AMBIGUOUS" if match.get("ambiguous") else "UNMATCHED"
            log.matching_details = match
            subscriber = extract_airtel_subscriber(parsed)
            callback_amount = extract_airtel_amount(parsed)
            pool = AirtelTransaction.objects.filter(
                environment=self.config.environment,
                status__in=[AirtelTransaction.STATUS_INITIATED, AirtelTransaction.STATUS_PENDING],
            )
            if subscriber:
                pool = pool.filter(customer_msisdn__endswith=subscriber)
            suggestions = candidate_suggestions(transactions=pool.order_by("-created_at")[:20], subscriber=subscriber, amount=callback_amount, received_at=log.created_at, environment=self.config.environment)
            log.candidate_suggestions = suggestions
            if len(suggestions) > 1:
                log.processing_state = "AMBIGUOUS"
                log.processing_error = "No strong identifier match; multiple investigation-only candidates found."
            log.save(update_fields=["processing_error", "processing_state", "matching_details", "candidate_suggestions"])
            logger.warning("airtel_callback_%s callback_log_id=%s", "ambiguous" if match.get("ambiguous") else "unmatched", log.pk)
            return log, True, 200

        log.transaction = airtel_tx
        status = extract_airtel_status(parsed)
        duplicate = airtel_tx.status == AirtelTransaction.STATUS_SUCCESS and bool(airtel_tx.processed_success_at)
        log.matched_identifier = match["value"]
        log.matched_field = match["field"]
        log.matching_details = match
        log.extracted_status = status

        callback_amount = extract_airtel_amount(parsed)
        log.extracted_amount = callback_amount
        log.processing_state = "MATCHED"
        log.save(update_fields=["transaction", "processing_state", "matched_identifier", "matched_field", "matching_details", "extracted_status", "extracted_amount"])
        if callback_amount is not None and callback_amount != airtel_tx.amount:
            log.processing_error = "Airtel callback amount does not match original payment attempt."
            log.processing_state = "PROCESSING_FAILED"
            log.save(update_fields=["transaction", "processing_error", "processing_state", "matched_identifier", "matched_field", "matching_details", "extracted_status", "extracted_amount"])
            airtel_tx.failure_reason = "Callback amount mismatch."
            airtel_tx.raw_callback = parsed
            # callback_verified is True only when signature_state == VERIFIED.
            # Auth disabled (NOT_CHECKED) is explicitly not the same as verified.
            airtel_tx.callback_verified = signature_valid
            airtel_tx.callback_received_at = timezone.now()
            airtel_tx.save(update_fields=["failure_reason", "raw_callback", "callback_verified", "callback_received_at", "updated_at"])
            return log, True, 400

        airtel_tx.raw_callback = parsed
        airtel_tx.callback_verified = signature_valid
        airtel_tx.callback_received_at = timezone.now()
        if status != AirtelTransaction.STATUS_UNKNOWN:
            airtel_tx.status = status
        else:
            airtel_tx.reconciliation_required = True
            airtel_tx.processing_note = "Callback returned no recognised status; existing status preserved."
        if status in TERMINAL_FAILURE_STATUSES:
            airtel_tx.failure_reason = str(
                _extract_nested(parsed, "data.transaction.message", "transaction.message", "message", "status.message")
                or "Airtel transaction failed."
            )[:500]
            airtel_tx.completed_at = timezone.now()
        store_confirmed_provider_references(airtel_tx, parsed)
        airtel_tx.save()

        if duplicate:
            log.duplicate = True
            log.processed = True
            log.processing_state = "DUPLICATE"
            log.processed_at = timezone.now()
            airtel_tx.duplicate_callback = True
            airtel_tx.save(update_fields=["duplicate_callback", "updated_at"])
            log.save(update_fields=["transaction", "duplicate", "processed", "processing_state", "processed_at", "matched_identifier", "matched_field", "matching_details", "extracted_status", "extracted_amount"])
            return log, True, 200

        if status == AirtelTransaction.STATUS_SUCCESS:
            try:
                self.apply_success(airtel_tx)
            except Exception as exc:
                log.processing_error = str(exc)[:1000]
                log.error_class = exc.__class__.__name__
                log.processing_state = "PROCESSING_FAILED"
                log.save(update_fields=["transaction", "processing_error", "error_class", "processing_state", "matched_identifier", "matched_field", "matching_details", "extracted_status", "extracted_amount"])
                logger.exception("callback_processing_failed callback_log_id=%s internal_reference=%s", log.pk, airtel_tx.internal_reference)
                return log, True, 500
            # apply_success mutates and saves its own locked copy of the row; reload
            # so this local reflects reconciliation_required/repayment_posted/etc.
            airtel_tx.refresh_from_db()

        log.processed = True
        if status == AirtelTransaction.STATUS_SUCCESS and not airtel_tx.repayment_posted and airtel_tx.reconciliation_required:
            # apply_success declined to post money (no linked contract, or a retry-chain
            # sibling already posted this customer action). This is not an ordinary
            # PROCESSED success — it must be visible as a distinct review outcome.
            log.processing_state = "MANUAL_REVIEW" if airtel_tx.potential_overpayment else "RECONCILIATION_REQUIRED"
        elif status == AirtelTransaction.STATUS_UNKNOWN:
            log.processing_state = "MATCHED"
        else:
            log.processing_state = "PROCESSED"
        log.processed_at = timezone.now()
        log.save(update_fields=["transaction", "processed", "processing_state", "processed_at", "matched_identifier", "matched_field", "matching_details", "extracted_status", "extracted_amount"])
        logger.info("airtel_callback_%s callback_log_id=%s internal_reference=%s", "success_applied" if status == AirtelTransaction.STATUS_SUCCESS else "matched", log.pk, airtel_tx.internal_reference)
        return log, True, 200

    def find_transaction(self, payload: dict[str, Any]) -> AirtelTransaction | None:
        return self.find_transaction_match(payload)[0]

    def find_transaction_match(self, payload: dict[str, Any]) -> tuple[AirtelTransaction | None, dict[str, Any]]:
        values = sorted(_collect_reference_values(payload))
        attempts = []
        fields = ("internal_reference", "provider_reference", "airtel_money_id", "airtel_transaction_id", "airtel_reference_id")
        for field in fields:
            for value in values:
                query = {field: value}
                if field in {"provider_reference", "airtel_transaction_id"}:
                    query["provider_id_confirmed"] = True
                matches = list(AirtelTransaction.objects.filter(**query).order_by("pk")[:2])
                attempts.append({"field": field, "value": value, "count": len(matches)})
                if len(matches) > 1:
                    return None, {"ambiguous": True, "error": "Multiple Airtel transactions matched callback identifier.", "attempts": attempts}
                if len(matches) == 1:
                    return matches[0], {"field": field, "value": value, "attempts": attempts}
        return None, {"error": "No matching Airtel transaction found.", "candidates": values, "attempts": attempts}

    @transaction.atomic
    def apply_success(self, airtel_tx: AirtelTransaction) -> AirtelTransaction:
        airtel_tx = AirtelTransaction.objects.select_for_update().get(pk=airtel_tx.pk)
        if airtel_tx.processed_success_at:
            return airtel_tx

        # Exactly-once protection across a retry chain: a stale attempt and the
        # fresh attempt that replaced it represent one customer payment action.
        # A late success for either must not double-credit if a sibling in the
        # same chain already posted. Lock siblings to serialize concurrent
        # postings within the same chain (no double credit under concurrency).
        chain = airtel_tx.retry_chain()
        sibling_ids = [t.pk for t in chain if t.pk != airtel_tx.pk]
        if sibling_ids:
            siblings = list(AirtelTransaction.objects.select_for_update().filter(pk__in=sibling_ids))
            posted_sibling = next((t for t in siblings if t.repayment_posted and t.processed_success_at), None)
            if posted_sibling:
                airtel_tx.potential_overpayment = True
                airtel_tx.reconciliation_required = True
                airtel_tx.processing_note = (
                    f"Potential duplicate/overpayment: retry-chain attempt {posted_sibling.internal_reference} "
                    "already posted this customer action. Manual review required before any further credit."
                )
                airtel_tx.save(update_fields=["potential_overpayment", "reconciliation_required", "processing_note", "updated_at"])
                logger.warning(
                    "airtel_success_review_required internal_reference=%s posted_sibling=%s",
                    airtel_tx.internal_reference,
                    posted_sibling.internal_reference,
                )
                return airtel_tx

        contract = None
        if airtel_tx.contract_id:
            contract_model = AirtelTransaction._meta.get_field("contract").remote_field.model
            contract = contract_model.objects.select_for_update().get(pk=airtel_tx.contract_id)
        if not contract:
            # TEST purpose transactions may complete as non-financial evidence.
            # DEPOSIT and INSTALLMENT transactions require a linked contract for financial posting;
            # without one they must enter reconciliation, not be silently marked processed.
            if airtel_tx.purpose == AirtelTransaction.PURPOSE_TEST:
                airtel_tx.processed_success_at = timezone.now()
                airtel_tx.completed_at = airtel_tx.processed_success_at
                airtel_tx.processing_note = "Test success received; no financial posting required."
                airtel_tx.save(update_fields=["processed_success_at", "completed_at", "processing_note", "updated_at"])
            elif airtel_tx.purpose == AirtelTransaction.PURPOSE_UPYA_REPAYMENT:
                # Upya owns this ledger. Nothing is posted locally; the USSD intent
                # worker confirms the allocation with Upya checkStatus and raises
                # it for review if Upya never shows it.
                airtel_tx.processed_success_at = timezone.now()
                airtel_tx.completed_at = airtel_tx.processed_success_at
                airtel_tx.processing_note = "Airtel success; allocation is Upya's. Tracked by the USSD payment intent."
                airtel_tx.save(update_fields=["processed_success_at", "completed_at", "processing_note", "updated_at"])
            else:
                airtel_tx.reconciliation_required = True
                airtel_tx.processing_note = (
                    f"Success received for {airtel_tx.purpose} but no linked contract exists; "
                    "manual reconciliation required — do not credit without operator review."
                )
                airtel_tx.save(update_fields=["reconciliation_required", "processing_note", "updated_at"])
                logger.warning(
                    "airtel_success_no_contract internal_reference=%s purpose=%s",
                    airtel_tx.internal_reference,
                    airtel_tx.purpose,
                )
            return airtel_tx

        payment_type = PaymentTransaction.TYPE_REPAYMENT
        if airtel_tx.purpose == AirtelTransaction.PURPOSE_DEPOSIT:
            payment_type = PaymentTransaction.TYPE_DEPOSIT
            # Deposit access days are determined by the central contract policy
            # (contract.deposit_access_days, defaulting to DEFAULT_DEPOSIT_ACCESS_DAYS=7).
            # Do not override them here. apply_payment_to_contract uses get_deposit_access_days().

        portal_tx = None
        if airtel_tx.payment_transaction_id:
            portal_tx = PaymentTransaction.objects.select_for_update().get(pk=airtel_tx.payment_transaction_id)
        if not portal_tx:
            portal_tx = PaymentTransaction.objects.create(
                payment_contract=contract,
                provider=PaymentTransaction.PROVIDER_AIRTEL,
                payment_type=payment_type,
                amount=airtel_tx.amount,
                commissionable_amount=Decimal("0") if payment_type == PaymentTransaction.TYPE_DEPOSIT else airtel_tx.amount,
                currency=airtel_tx.currency,
                phone=airtel_tx.customer_msisdn,
                network=PaymentTransaction.NETWORK_AIRTEL,
                internal_reference=airtel_tx.internal_reference[:30],
                provider_reference=confirmed_provider_reference(airtel_tx),
                status=PaymentTransaction.STATUS_PAID,
                raw_request=airtel_tx.raw_request,
                raw_response=airtel_tx.raw_response,
                webhook_payload=airtel_tx.raw_callback,
                initiated_at=airtel_tx.created_at,
                paid_at=timezone.now(),
                balance_before=contract.deposit_remaining if payment_type == PaymentTransaction.TYPE_DEPOSIT else contract.remaining_amount,
            )
            airtel_tx.payment_transaction = portal_tx
        elif portal_tx.status != PaymentTransaction.STATUS_PAID:
            portal_tx.status = PaymentTransaction.STATUS_PAID
            portal_tx.paid_at = timezone.now()
            portal_tx.provider_reference = confirmed_provider_reference(airtel_tx)
            portal_tx.webhook_payload = airtel_tx.raw_callback
            portal_tx.raw_response = airtel_tx.raw_response
            portal_tx.save(update_fields=["status", "paid_at", "provider_reference", "webhook_payload", "raw_response", "updated_at"])

        result = apply_payment_to_contract(
            contract,
            airtel_tx.amount,
            payment_type=payment_type,
            accumulate_partial_days=(
                airtel_tx.environment == "staging"
                and payment_type == PaymentTransaction.TYPE_REPAYMENT
            ),
        )
        portal_tx.balance_after = contract.deposit_remaining if payment_type == PaymentTransaction.TYPE_DEPOSIT else contract.remaining_amount
        portal_tx.save(update_fields=["balance_after", "updated_at"])
        finalize_paid_transaction_commission(portal_tx)
        airtel_tx.processed_success_at = timezone.now()
        airtel_tx.completed_at = airtel_tx.processed_success_at
        airtel_tx.repayment_posted = True
        airtel_tx.full_repayment_days_covered = result.get("days_extended", 0)
        airtel_tx.partial_credit_balance = result.get("partial_credit", Decimal("0"))
        airtel_tx.processing_note = f"Applied to contract {contract.contract_number}; days_extended={result.get('days_extended', 0)}"
        airtel_tx.save(update_fields=["payment_transaction", "processed_success_at", "completed_at", "repayment_posted", "full_repayment_days_covered", "partial_credit_balance", "processing_note", "updated_at"])
        # Receipt to the customer only once the credit is committed: a rolled
        # back posting must never produce a "payment received" message.
        transaction.on_commit(lambda: _notify_customer_of_confirmed_payment(portal_tx.pk))
        return airtel_tx


def _notify_customer_of_confirmed_payment(payment_transaction_id):
    try:
        from portal.views import _send_payment_notifications

        tx = PaymentTransaction.objects.select_related("payment_contract").get(pk=payment_transaction_id)
        if tx.status == PaymentTransaction.STATUS_PAID:
            _send_payment_notifications(tx, tx.payment_contract)
    except Exception:
        logger.exception("Airtel payment receipt notification failed for payment %s", payment_transaction_id)


class AirtelDisbursementService:
    def __init__(self, client: AirtelClient | None = None):
        self.client = client or AirtelClient()

    def create_disbursement(self, payload: dict[str, Any], *, approved: bool = False) -> dict[str, Any]:
        if not approved or not getattr(settings, "PAYOUTS_ALLOW_LIVE_DISBURSEMENTS", False):
            return {"ok": False, "message": "Airtel disbursements are disabled until explicit payout approval is enabled."}
        return self.client.post(self.client.config.disbursement_path, payload)


class AirtelMerchantRegistrationService:
    """Reserved for Airtel merchant registration workflows when Airtel enables them."""

    def __init__(self, client: AirtelClient | None = None):
        self.client = client or AirtelClient()
