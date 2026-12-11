"""Tenga USSD menu (Africa's Talking, *384*34#).

Root menu (exact):
    TENGA
    1. Kulipila / Pay
    2. Account yanga / Balance

Pay:      amount -> account reference -> confirm -> one durable intent.
          The worker asks Airtel to prompt the customer after the session
          ends. Airtel collects the PIN; this menu never asks for it.
Balance:  account reference -> the caller must be the account holder ->
          Upya's balance on screen -> the same snapshot by SMS, once.

Every financial figure shown comes from Upya at request time.
"""
from __future__ import annotations

import hashlib
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from integrations.upya.exceptions import UpyaCustomerNotFound, UpyaError
from integrations.upya.phone import InvalidMalawiMobile, normalize_malawi_mobile

from .account_service import CustomerFinanceAccountService
from .at_security import hit_rate_limit, rate_count
from .models import USSDPaymentIntent, USSDSession

logger = logging.getLogger(__name__)

ROOT_MENU = "TENGA\n1. Kulipila / Pay\n2. Account yanga / Balance"

MSG_UNAVAILABLE = "Tenga USSD sikupezeka panopa.\nTenga USSD is not available right now."
MSG_PAY_UNAVAILABLE = (
    "Kulipila pa USSD sikunayambe.\nUSSD payment is not available yet. "
    "Please pay with Airtel Money as usual."
)
MSG_ENTER_AMOUNT = "Lowetsani ndalama (MWK):\nEnter amount (MWK):"
MSG_ENTER_REFERENCE = "Lowetsani nambala ya akaunti:\nEnter account number:"
MSG_INVALID_OPTION = "Mwasankha molakwika.\nInvalid option."
MSG_CANCELLED = "Mwaletsa. Palibe ndalama zachotsedwa.\nCancelled. No money was taken."
MSG_TOO_MANY = "Mwayesa kangapo. Yesaninso pakapita ola.\nToo many attempts. Try again in an hour."
MSG_UPYA_DOWN = "Sitikutha kupeza akaunti panopa. Yesaninso.\nWe cannot reach accounts right now. Please try again."
MSG_NO_ACCOUNT = "Sitinapeze akaunti ya nambala yanuyi.\nNo account found for this number and account."
MSG_BAD_REFERENCE = "Nambala ya akaunti siyolondola.\nWe could not use that account number."
MSG_SESSION = "Gawo latha. Imbaninso *384*34#.\nSession ended. Please dial again."
MSG_PAY_PENDING = (
    "Zikomo. Airtel Money ikufunsani PIN yanu posachedwa.\n"
    "Thank you. Airtel Money will ask for your PIN shortly. "
    "Payment is pending until confirmed."
)

REFERENCE_RE = re.compile(r"^[A-Z0-9][A-Z0-9-]{3,39}$")
HOUR = 3600


def ussd_continue(text):
    return f"CON {text}"


def ussd_end(text):
    return f"END {text}"


@dataclass(frozen=True)
class UssdRequest:
    session_id: str
    service_code: str
    phone_number: str
    text: str
    network_code: str = ""


class UssdProviderAdapter:
    """Parses Africa's Talking's form POST: sessionId, serviceCode, phoneNumber, text, networkCode."""

    required_fields = ("sessionId", "phoneNumber", "serviceCode")

    def parse_request(self, request):
        names = (*self.required_fields, "text", "networkCode")
        values = {name: (request.POST.get(name) or "").strip() for name in names}
        if any(not values[name] for name in self.required_fields):
            raise ValueError("Missing required USSD provider fields.")
        expected = getattr(settings, "USSD_SERVICE_CODE", "")
        if expected and values["serviceCode"] != expected:
            raise ValueError("Unexpected USSD service code.")
        return UssdRequest(
            values["sessionId"][:128],
            values["serviceCode"][:64],
            values["phoneNumber"][:32],
            values["text"][:200],
            values["networkCode"][:20],
        )


def ussd_payments_ready():
    """USSD pay is live only when every precondition is configured."""
    if not getattr(settings, "USSD_PAYMENTS_ENABLED", False):
        return False
    if getattr(settings, "UPYA_AIRTEL_REFERENCE_FIELD", "") != "reference":
        return False
    try:
        from .airtel_client import AirtelConfig

        return bool(AirtelConfig.from_settings().collections_enabled)
    except Exception:
        return False


def parse_amount(token):
    cleaned = (token or "").replace(",", "").replace(" ", "")
    if not cleaned.isdigit() or len(cleaned) > 9:
        return None
    amount = int(cleaned)
    if amount < settings.USSD_PAYMENT_MIN_MWK or amount > settings.USSD_PAYMENT_MAX_MWK:
        return None
    return Decimal(amount)


def normalize_reference(token):
    cleaned = re.sub(r"\s+", "", (token or "")).upper()
    return cleaned if REFERENCE_RE.match(cleaned) else None


def money(value):
    return f"MWK {Decimal(value):,.0f}"


def _hash(value):
    return hashlib.sha256(str(value).encode()).hexdigest()[:24]


class TengaUssdService:
    def __init__(self, account_service=None):
        self.accounts = account_service or CustomerFinanceAccountService()

    # ── entry point ──────────────────────────────────────────────────────
    def handle(self, event, authenticated=True):
        """Return (response_text, outcome). outcome is a short audit label."""
        if not getattr(settings, "USSD_ENABLED", False):
            return ussd_end(MSG_UNAVAILABLE), "disabled"
        if not authenticated:
            return ussd_end(MSG_UNAVAILABLE), "unauthenticated"
        try:
            mobile = normalize_malawi_mobile(event.phone_number)
        except InvalidMalawiMobile:
            return ussd_end(MSG_UNAVAILABLE), "invalid_msisdn"

        now = timezone.now()
        with transaction.atomic():
            session, created = self._lock_session(event, mobile, now)
            if session is None:
                return ussd_end(MSG_SESSION), "session_mismatch"
            if not created and session.expires_at <= now:
                return ussd_end(MSG_SESSION), "session_expired"
            # A provider retry of the same step gets the same answer, without
            # repeating lookups, rate-limit hits or intent creation.
            if not created and session.last_response and session.last_text == event.text:
                return session.last_response, "replay"
            response, outcome = self._route(session, event, mobile, now)
            session.last_text = event.text
            session.last_response = response
            session.request_count += 1
            if response.startswith("END"):
                session.ended_at = now
            session.save()
        return response, outcome

    def _lock_session(self, event, mobile, now):
        ttl = timedelta(minutes=settings.USSD_SESSION_TTL_MINUTES)
        try:
            with transaction.atomic():
                session, created = USSDSession.objects.get_or_create(
                    session_id=event.session_id,
                    defaults={
                        "normalized_mobile": mobile,
                        "service_code": event.service_code,
                        "provider": settings.USSD_PROVIDER,
                        "expires_at": now + ttl,
                        "correlation_id": uuid.uuid4().hex[:16],
                    },
                )
        except IntegrityError:
            session, created = USSDSession.objects.get(session_id=event.session_id), False
        session = USSDSession.objects.select_for_update().get(pk=session.pk)
        # A session id is bound to the caller and service code that opened it.
        if session.normalized_mobile != mobile or session.service_code != event.service_code:
            logger.warning("ussd_session_binding_mismatch session=%s", session.correlation_id)
            return None, False
        return session, created

    # ── routing ─────────────────────────────────────────────────────────
    def _route(self, session, event, mobile, now):
        parts = event.text.split("*") if event.text else []
        if not parts:
            session.state = "ROOT"
            return ussd_continue(ROOT_MENU), "root"
        if parts[0] == "1":
            return self._pay(session, event, mobile, parts[1:])
        if parts[0] == "2":
            return self._balance(session, event, mobile, parts[1:], now)
        return ussd_end(MSG_INVALID_OPTION), "invalid_option"

    # ── pay ─────────────────────────────────────────────────────────────
    def _pay(self, session, event, mobile, steps):
        if not ussd_payments_ready():
            return ussd_end(MSG_PAY_UNAVAILABLE), "pay_unavailable"
        if not steps:
            session.state = "PAY_AMOUNT"
            return ussd_continue(MSG_ENTER_AMOUNT), "pay_amount_prompt"
        amount = parse_amount(steps[0])
        if amount is None:
            return ussd_end(
                f"Ndalama siyolondola (MWK {settings.USSD_PAYMENT_MIN_MWK:,}-{settings.USSD_PAYMENT_MAX_MWK:,}).\n"
                f"Invalid amount."
            ), "pay_invalid_amount"
        if len(steps) == 1:
            session.state = "PAY_REFERENCE"
            session.selected_payment_amount = amount
            return ussd_continue(MSG_ENTER_REFERENCE), "pay_reference_prompt"
        reference = normalize_reference(steps[1])
        if len(steps) == 2:
            return self._pay_confirm(session, mobile, amount, reference)
        if len(steps) == 3:
            if steps[2] == "2":
                session.state = "PAY_CANCELLED"
                return ussd_end(MSG_CANCELLED), "pay_cancelled"
            if steps[2] != "1":
                return ussd_end(MSG_INVALID_OPTION), "invalid_option"
            # Only confirm what this session actually checked and showed.
            if (
                session.state != "PAY_CONFIRM"
                or reference is None
                or session.selected_contract_number != reference
                or session.selected_payment_amount != amount
            ):
                return ussd_end(MSG_SESSION), "pay_confirm_mismatch"
            return self._create_intent(session, event, mobile, amount, reference)
        return ussd_end(MSG_INVALID_OPTION), "invalid_option"

    def _pay_confirm(self, session, mobile, amount, reference):
        if reference is None:
            self._count_failure(mobile)
            return ussd_end(MSG_BAD_REFERENCE), "pay_bad_reference"
        if self._over_limits(mobile, reference):
            return ussd_end(MSG_TOO_MANY), "rate_limited"
        try:
            option = self.accounts.get_account_summary(reference)
        except UpyaCustomerNotFound:
            option = None
        except UpyaError:
            return ussd_end(MSG_UPYA_DOWN), "upya_unavailable"
        if option is None:
            self._count_failure(mobile)
            return ussd_end(MSG_BAD_REFERENCE), "pay_reference_not_found"
        status = str(option.unit_status or "").upper()
        if status == "PAIDOFF":
            return ussd_end("Akaunti iyi yalipidwa yonse.\nThis account is fully paid."), "pay_paid_off"
        if status in {"REPOSSESSED", "WRITEOFF"}:
            return ussd_end("Chonde lumikizanani ndi Tenga.\nPlease contact Tenga about this account."), "pay_blocked_status"
        session.state = "PAY_CONFIRM"
        session.selected_contract_number = reference
        session.selected_payment_amount = amount
        # The payer may be anyone; no holder name or balance is shown here.
        return ussd_continue(
            f"Lipirani {money(amount)} ku akaunti {reference}?\n"
            f"Pay {money(amount)} to account {reference}?\n"
            "1. Inde / Yes\n2. Ayi / No"
        ), "pay_confirm_prompt"

    def _create_intent(self, session, event, mobile, amount, reference):
        key = f"ussd:{session.session_id}"
        intent = USSDPaymentIntent.objects.filter(idempotency_key=key).first()
        if intent is None:
            try:
                with transaction.atomic():
                    intent = USSDPaymentIntent.objects.create(
                        phone_number=mobile,
                        session_id=session.session_id,
                        service_code=event.service_code,
                        amount=amount,
                        contract_number=reference,
                        raw_text=event.text,
                        idempotency_key=key,
                        correlation_id=session.correlation_id,
                        expires_at=timezone.now() + timedelta(seconds=settings.USSD_INTENT_TTL_SECONDS),
                    )
            except IntegrityError:
                intent = USSDPaymentIntent.objects.get(idempotency_key=key)
        session.state = "PAY_PENDING"
        logger.info("ussd_payment_intent_created intent=%s correlation=%s", intent.pk, session.correlation_id)
        return ussd_end(MSG_PAY_PENDING), "pay_intent_created"

    # ── balance ─────────────────────────────────────────────────────────
    def _balance(self, session, event, mobile, steps, now):
        if not steps:
            session.state = "BALANCE_REFERENCE"
            return ussd_continue(MSG_ENTER_REFERENCE), "balance_reference_prompt"
        if len(steps) > 1:
            return ussd_end(MSG_INVALID_OPTION), "invalid_option"
        reference = normalize_reference(steps[0])
        if self._over_limits(mobile, reference or steps[0], balance=True):
            return ussd_end(MSG_TOO_MANY), "rate_limited"
        if reference is None:
            self._count_failure(mobile)
            return ussd_end(MSG_NO_ACCOUNT), "balance_not_entitled"
        try:
            option = self.accounts.get_account_summary(reference)
            entitled = option is not None and self._caller_owns(option, mobile)
        except UpyaCustomerNotFound:
            option, entitled = None, False
        except UpyaError:
            return ussd_end(MSG_UPYA_DOWN), "upya_unavailable"
        if not entitled:
            # Same words whether the account does not exist or is someone else's.
            self._count_failure(mobile)
            return ussd_end(MSG_NO_ACCOUNT), "balance_not_entitled"
        session.state = "BALANCE_SHOWN"
        session.selected_contract_number = option.contract_number
        as_of = timezone.localtime(now).strftime("%d %b %Y %H:%M")
        lines = ["TENGA", f"Akaunti/Account: {reference}"]
        if option.balance is not None:
            lines.append(f"Ngongole/Balance: {money(option.balance)}")
        else:
            lines.append("Ngongole/Balance: sizikudziwika / unavailable")
        if option.expected_payment is not None:
            lines.append(f"Muyenera/Due: {money(option.expected_payment)}")
        lines.append(f"Pofika/As of {as_of}")
        if option.balance is not None and settings.USSD_BALANCE_SMS_ENABLED:
            self._queue_balance_sms(session, mobile, reference, option, as_of)
            lines.append("SMS ikubwera / SMS on its way")
        return ussd_end("\n".join(lines)), "balance_shown"

    def _caller_owns(self, option, mobile):
        if option.mobile:
            try:
                return normalize_malawi_mobile(option.mobile) == mobile
            except InvalidMalawiMobile:
                return False
        # No mobile on the option: fall back to Upya's subscriber lookup.
        contracts = self.accounts.get_contracts_for_customer(mobile) or []
        return any(item.contract_number == option.contract_number for item in contracts)

    def _queue_balance_sms(self, session, mobile, reference, option, as_of):
        try:
            from communications.models import SMSLog
            from communications.outbox import queue_sms
            from communications.templates import render_sms_template

            due_line = ""
            if option.expected_payment is not None:
                due_line = f"Muyenera/Due: MWK{option.expected_payment:,.0f}\n"
            message = render_sms_template(
                "balance", "en",
                account=reference,
                balance=f"{option.balance:,.0f}",
                due_line=due_line,
                as_of=as_of,
            )
            queue_sms(
                mobile, message, SMSLog.PURPOSE_BALANCE,
                dedupe_key=f"ussd-balance:{session.session_id}",
                correlation_id=session.correlation_id,
                dispatch_now=True,
            )
        except Exception:
            logger.exception("ussd_balance_sms_queue_failed correlation=%s", session.correlation_id)

    # ── abuse controls ──────────────────────────────────────────────────
    def _count_failure(self, mobile):
        hit_rate_limit(f"ussd:fail:{_hash(mobile)}", 10**6, HOUR)

    def _over_limits(self, mobile, reference, balance=False):
        caller = _hash(mobile)
        if rate_count(f"ussd:fail:{caller}", HOUR) >= settings.USSD_FAILED_LOOKUP_LIMIT:
            return True
        if balance and hit_rate_limit(f"ussd:bal:{caller}", settings.USSD_BALANCE_RATE_LIMIT, HOUR):
            return True
        if hit_rate_limit(f"ussd:ref:{_hash(reference)}", settings.USSD_REFERENCE_RATE_LIMIT, HOUR):
            return True
        return hit_rate_limit(f"ussd:any:{caller}", settings.USSD_LOOKUP_RATE_LIMIT, settings.USSD_LOOKUP_RATE_WINDOW)
