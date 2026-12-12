import random
from datetime import timedelta

from django.db import models
from django.utils import timezone


class SMSLog(models.Model):
    """The SMS outbox. One row per message we intend to send.

    Status ladder (a later report never moves a row back down it):
    queued -> sending -> accepted (provider took it) -> sent (handed to the
    network) -> delivered. Failure ends are failed / expired / cancelled.
    unknown means the provider call timed out after it may have been sent:
    it is never resent automatically.
    """

    STATUS_QUEUED = "queued"
    STATUS_SENDING = "sending"
    STATUS_ACCEPTED = "accepted"
    STATUS_SENT = "sent"
    STATUS_DELIVERED = "delivered"
    STATUS_FAILED = "failed"
    STATUS_UNKNOWN = "unknown"
    STATUS_EXPIRED = "expired"
    STATUS_CANCELLED = "cancelled"
    STATUS_PENDING_CONFIG = "pending_config"

    STATUS_CHOICES = [
        (STATUS_QUEUED, "Queued"),
        (STATUS_SENDING, "Sending"),
        (STATUS_ACCEPTED, "Accepted by provider"),
        (STATUS_SENT, "Sent to network"),
        (STATUS_DELIVERED, "Delivered"),
        (STATUS_FAILED, "Failed"),
        (STATUS_UNKNOWN, "Unknown (check provider)"),
        (STATUS_EXPIRED, "Expired, not sent"),
        (STATUS_CANCELLED, "Cancelled"),
        (STATUS_PENDING_CONFIG, "Pending Config"),
    ]
    # Rank used to ignore out-of-order delivery reports.
    STATUS_RANK = {
        STATUS_QUEUED: 0, STATUS_PENDING_CONFIG: 0, STATUS_SENDING: 1, STATUS_UNKNOWN: 2,
        STATUS_ACCEPTED: 3, STATUS_SENT: 4, STATUS_DELIVERED: 9, STATUS_FAILED: 9,
        STATUS_EXPIRED: 9, STATUS_CANCELLED: 9,
    }
    TERMINAL_STATUSES = (STATUS_DELIVERED, STATUS_FAILED, STATUS_EXPIRED, STATUS_CANCELLED)

    PURPOSE_PAYMENT_CONFIRMATION = "payment_confirmation"
    PURPOSE_OTP = "otp"
    PURPOSE_DUE_REMINDER = "due_reminder"
    PURPOSE_PAYMENT_DUE_TODAY = "payment_due_today"
    PURPOSE_ARREARS_REMINDER = "arrears_reminder"
    PURPOSE_GENERAL = "general"
    PURPOSE_APPROVAL = "approval"
    PURPOSE_BALANCE = "balance"

    PURPOSE_CHOICES = [
        (PURPOSE_PAYMENT_CONFIRMATION, "Payment Confirmation"),
        (PURPOSE_OTP, "OTP"),
        (PURPOSE_DUE_REMINDER, "Due Reminder"),
        (PURPOSE_PAYMENT_DUE_TODAY, "Payment Due Today"),
        (PURPOSE_ARREARS_REMINDER, "Arrears Reminder"),
        (PURPOSE_GENERAL, "General"),
        (PURPOSE_APPROVAL, "Application approved"),
        (PURPOSE_BALANCE, "Balance (USSD)"),
    ]

    phone_number = models.CharField(max_length=30)
    message = models.TextField()
    purpose = models.CharField(max_length=50, choices=PURPOSE_CHOICES)
    contract = models.ForeignKey(
        "contracts.Contract", null=True, blank=True, on_delete=models.SET_NULL, related_name="sms_logs"
    )
    payment_contract = models.ForeignKey(
        "portal.PaymentContract", null=True, blank=True, on_delete=models.SET_NULL, related_name="sms_logs"
    )
    application = models.ForeignKey(
        "applications.FinancingApplication", null=True, blank=True, on_delete=models.SET_NULL, related_name="sms_logs"
    )
    payment_transaction = models.ForeignKey(
        "portal.PaymentTransaction", null=True, blank=True, on_delete=models.SET_NULL, related_name="sms_logs"
    )
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default=STATUS_QUEUED)
    provider = models.CharField(max_length=50, default="twilio")
    provider_message_id = models.CharField(max_length=120, blank=True, null=True)
    error_message = models.TextField(blank=True, null=True)
    language = models.CharField(max_length=10, default="ny")
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(blank=True, null=True)
    # Outbox fields
    dedupe_key = models.CharField(max_length=200, unique=True, null=True, blank=True)
    environment = models.CharField(max_length=20, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=3)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    provider_status = models.CharField(max_length=60, blank=True)
    provider_status_code = models.CharField(max_length=10, blank=True)
    failure_reason = models.CharField(max_length=120, blank=True)
    cost = models.CharField(max_length=40, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    last_report_at = models.DateTimeField(null=True, blank=True)
    correlation_id = models.CharField(max_length=40, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["phone_number"]),
            models.Index(fields=["purpose", "status"]),
            models.Index(fields=["created_at"]),
            models.Index(fields=["status", "next_attempt_at"]),
            models.Index(fields=["provider_message_id"]),
        ]

    def __str__(self):
        return f"{self.masked_phone} - {self.purpose} - {self.status}"

    @property
    def masked_phone(self):
        digits = "".join(ch for ch in str(self.phone_number or "") if ch.isdigit())
        return f"{digits[:5]}***{digits[-3:]}" if len(digits) >= 7 else "***"

    @property
    def is_expired(self):
        return bool(self.expires_at and self.expires_at <= timezone.now())

    @property
    def can_retry(self):
        """HQ may requeue a message only if nothing could have reached the phone
        twice by accident (failed / pending_config) or an operator has checked
        the provider (unknown), and the content is still current."""
        return self.status in (self.STATUS_FAILED, self.STATUS_UNKNOWN, self.STATUS_PENDING_CONFIG) and not self.is_expired


class SMSDeliveryReport(models.Model):
    """Raw delivery report from the provider, stored once per distinct report."""

    sms = models.ForeignKey(SMSLog, null=True, blank=True, on_delete=models.SET_NULL, related_name="delivery_reports")
    provider = models.CharField(max_length=40, default="africastalking")
    provider_message_id = models.CharField(max_length=120, db_index=True)
    status = models.CharField(max_length=40)
    failure_reason = models.CharField(max_length=120, blank=True)
    network_code = models.CharField(max_length=20, blank=True)
    retry_count = models.CharField(max_length=10, blank=True)
    phone_masked = models.CharField(max_length=32, blank=True)
    applied = models.BooleanField(default=False)
    note = models.CharField(max_length=200, blank=True)
    fingerprint = models.CharField(max_length=64, unique=True)
    received_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-received_at"]


def default_otp_expiry():
    return timezone.now() + timedelta(minutes=10)


class PhoneOTP(models.Model):
    STATUS_NOT_SENT = "not_sent"
    STATUS_SENT = "sent"
    STATUS_VERIFIED = "verified"
    STATUS_FAILED = "failed"
    STATUS_SKIPPED = "skipped"

    phone_number = models.CharField(max_length=30)
    otp_code = models.CharField(max_length=10)
    contract = models.ForeignKey("contracts.Contract", null=True, blank=True, on_delete=models.SET_NULL)
    payment_contract = models.ForeignKey("portal.PaymentContract", null=True, blank=True, on_delete=models.SET_NULL)
    application = models.ForeignKey(
        "applications.FinancingApplication", null=True, blank=True, on_delete=models.SET_NULL, related_name="phone_otps"
    )
    is_verified = models.BooleanField(default=False)
    attempts = models.PositiveIntegerField(default=0)
    expires_at = models.DateTimeField(default=default_otp_expiry)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["phone_number", "created_at"]),
            models.Index(fields=["is_verified", "expires_at"]),
        ]

    @classmethod
    def generate_code(cls):
        return str(random.randint(100000, 999999))

    @property
    def is_expired(self):
        return timezone.now() > self.expires_at

    def __str__(self):
        return f"{self.phone_number} - {'verified' if self.is_verified else 'pending'}"
