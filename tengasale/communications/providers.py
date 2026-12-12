"""SMS provider adapters.

Each adapter returns a SendResult. Nothing here marks a message delivered:
delivery is only ever recorded from the provider's delivery report.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

# Outcomes of one send attempt.
OUTCOME_ACCEPTED = "accepted"      # provider took the message (not yet delivered)
OUTCOME_RETRY = "retry"            # definitely not sent; safe to try again later
OUTCOME_FAILED = "failed"          # definitely not sent; retrying will not help
OUTCOME_UNKNOWN = "unknown"        # may have been sent; never resend automatically
OUTCOME_CONFIG = "pending_config"  # our configuration is incomplete or rejected

AT_LIVE_API = "https://api.africastalking.com"
AT_SANDBOX_API = "https://api.sandbox.africastalking.com"

# Per-recipient statusCode values from the Africa's Talking messaging API.
AT_ACCEPTED_CODES = {100, 101, 102}  # Processed, Sent, Queued
AT_RETRY_CODES = {405, 500, 501, 502}  # InsufficientBalance, gateway errors
AT_CONFIG_CODES = {402}  # InvalidSenderId
AT_FAILED_CODES = {401, 403, 404, 406, 407}  # RiskHold, InvalidPhoneNumber, UnsupportedNumberType, UserInBlacklist, CouldNotRoute


@dataclass
class SendResult:
    outcome: str
    provider_message_id: str = ""
    status_code: str = ""
    status_text: str = ""
    cost: str = ""
    error: str = ""


class AfricasTalkingSMSProvider:
    name = "africastalking"

    def __init__(self, *, username, api_key, environment, sender_id="", timeout=10.0, session=None):
        self.username = (username or "").strip()
        self.api_key = (api_key or "").strip()
        self.environment = (environment or "").strip().lower()
        self.sender_id = (sender_id or "").strip()
        self.timeout = timeout
        self.session = session or requests.Session()

    @classmethod
    def from_settings(cls, session=None):
        return cls(
            username=getattr(settings, "AFRICASTALKING_USERNAME", ""),
            api_key=getattr(settings, "AFRICASTALKING_API_KEY", ""),
            environment=getattr(settings, "AFRICASTALKING_ENVIRONMENT", "sandbox"),
            sender_id=getattr(settings, "AFRICASTALKING_SENDER_ID", ""),
            timeout=getattr(settings, "AFRICASTALKING_TIMEOUT_SECONDS", 10.0),
            session=session,
        )

    @property
    def api_base(self):
        return AT_SANDBOX_API if self.environment == "sandbox" else AT_LIVE_API

    def config_errors(self):
        errors = []
        if not self.username:
            errors.append("AFRICASTALKING_USERNAME is not set.")
        if not self.api_key:
            errors.append("AFRICASTALKING_API_KEY is not set.")
        if self.environment not in ("sandbox", "live"):
            errors.append("AFRICASTALKING_ENVIRONMENT must be 'sandbox' or 'live'.")
        # The sandbox only accepts the username "sandbox"; a live app never uses it.
        if self.environment == "sandbox" and self.username and self.username != "sandbox":
            errors.append("Sandbox mode needs AFRICASTALKING_USERNAME=sandbox.")
        if self.environment == "live" and self.username == "sandbox":
            errors.append("Live mode cannot use the sandbox username.")
        return errors

    def send(self, phone, message):
        errors = self.config_errors()
        if errors:
            return SendResult(OUTCOME_CONFIG, error=" ".join(errors))
        data = {"username": self.username, "to": phone, "message": message, "bulkSMSMode": "1"}
        if self.sender_id:
            data["from"] = self.sender_id
        headers = {"apiKey": self.api_key, "Accept": "application/json"}
        url = f"{self.api_base}/version1/messaging"
        try:
            response = self.session.post(url, data=data, headers=headers, timeout=self.timeout)
        except requests.ConnectTimeout:
            return SendResult(OUTCOME_RETRY, error="Could not connect to Africa's Talking (connect timeout).")
        except requests.ConnectionError as exc:
            # A refused or failed connection never reached the API.
            if "timed out" in str(exc).lower() or "reset" in str(exc).lower():
                return SendResult(OUTCOME_UNKNOWN, error="Connection dropped after the request may have been sent.")
            return SendResult(OUTCOME_RETRY, error="Could not connect to Africa's Talking.")
        except requests.Timeout:
            return SendResult(OUTCOME_UNKNOWN, error="Africa's Talking did not answer in time; the message may have been sent.")
        except requests.RequestException as exc:
            return SendResult(OUTCOME_UNKNOWN, error=f"Request error: {exc.__class__.__name__}")

        if response.status_code in (401, 403):
            return SendResult(OUTCOME_CONFIG, status_code=str(response.status_code), error="Africa's Talking rejected the API key or username.")
        if response.status_code >= 500:
            return SendResult(OUTCOME_RETRY, status_code=str(response.status_code), error=f"Africa's Talking HTTP {response.status_code}.")
        try:
            payload = response.json()
        except ValueError:
            text = (response.text or "")[:200]
            if response.ok:
                return SendResult(OUTCOME_UNKNOWN, status_code=str(response.status_code), error="Unreadable success response.")
            return SendResult(OUTCOME_FAILED, status_code=str(response.status_code), error=text or "Request rejected.")
        recipients = ((payload or {}).get("SMSMessageData") or {}).get("Recipients") or []
        if not recipients:
            note = ((payload or {}).get("SMSMessageData") or {}).get("Message") or "No recipient in response."
            # e.g. "InvalidSenderId" comes back here with no recipients.
            if "sender" in str(note).lower():
                return SendResult(OUTCOME_CONFIG, status_text=str(note)[:60], error=str(note)[:300])
            return SendResult(OUTCOME_FAILED, status_text=str(note)[:60], error=str(note)[:300])
        item = recipients[0]
        try:
            code = int(item.get("statusCode"))
        except (TypeError, ValueError):
            code = 0
        result = SendResult(
            OUTCOME_FAILED,
            provider_message_id=str(item.get("messageId") or "")[:120],
            status_code=str(code or ""),
            status_text=str(item.get("status") or "")[:60],
            cost=str(item.get("cost") or "")[:40],
        )
        if code in AT_ACCEPTED_CODES:
            result.outcome = OUTCOME_ACCEPTED
        elif code in AT_RETRY_CODES:
            result.outcome = OUTCOME_RETRY
            result.error = result.status_text
        elif code in AT_CONFIG_CODES:
            result.outcome = OUTCOME_CONFIG
            result.error = result.status_text
        else:
            result.outcome = OUTCOME_FAILED
            result.error = result.status_text or "Rejected by provider."
        return result


class TwilioSMSProvider:
    """Kept for deployments that still use Twilio. Same outcome contract."""

    name = "twilio"
    environment = "live"

    def __init__(self):
        self.sid = getattr(settings, "TWILIO_ACCOUNT_SID", "")
        self.token = getattr(settings, "TWILIO_AUTH_TOKEN", "")
        self.from_number = getattr(settings, "TWILIO_PHONE_NUMBER", "")

    def config_errors(self):
        errors = []
        if not (self.sid and self.token and self.from_number):
            errors.append("Twilio credentials are missing.")
        try:
            from twilio.rest import Client  # noqa: F401
        except ImportError:
            errors.append("twilio package is not installed.")
        return errors

    def send(self, phone, message):
        errors = self.config_errors()
        if errors:
            return SendResult(OUTCOME_CONFIG, error=" ".join(errors))
        from twilio.rest import Client
        try:
            result = Client(self.sid, self.token).messages.create(body=message, from_=self.from_number, to=phone)
        except Exception as exc:  # the SDK does not separate timeouts cleanly
            logger.warning("twilio_send_failed error=%s", exc.__class__.__name__)
            return SendResult(OUTCOME_UNKNOWN, error=f"Twilio error: {exc.__class__.__name__}")
        return SendResult(OUTCOME_ACCEPTED, provider_message_id=getattr(result, "sid", "") or "", status_text=str(getattr(result, "status", "") or ""))


class UnconfiguredSMSProvider:
    name = "none"
    environment = ""

    def __init__(self, reason):
        self.reason = reason

    def config_errors(self):
        return [self.reason]

    def send(self, phone, message):
        return SendResult(OUTCOME_CONFIG, error=self.reason)


def get_sms_provider():
    if not getattr(settings, "SMS_ENABLED", False):
        return UnconfiguredSMSProvider("SMS_ENABLED is false.")
    name = getattr(settings, "SMS_PROVIDER", "africastalking")
    if name == "africastalking":
        return AfricasTalkingSMSProvider.from_settings()
    if name == "twilio":
        return TwilioSMSProvider()
    return UnconfiguredSMSProvider(f"Unknown SMS_PROVIDER {name!r}.")


def sms_config_status():
    """Safe summary for HQ and the sms_check command. Never includes secrets."""
    provider = get_sms_provider()
    errors = provider.config_errors()
    return {
        "enabled": bool(getattr(settings, "SMS_ENABLED", False)),
        "provider": getattr(settings, "SMS_PROVIDER", ""),
        "environment": getattr(provider, "environment", ""),
        "sender_id": getattr(provider, "sender_id", "") or "",
        "ready": not errors,
        "errors": errors,
    }
