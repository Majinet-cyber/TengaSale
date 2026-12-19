from django.db import models
from django.utils import timezone


class PayTriggerCommand(models.Model):
    """
    Every command Tenga means to send to PayTrigger, written before it is sent.

    The key makes a command idempotent: asking twice for the same thing (the same repayment state
    for the same contract, say) finds the first row instead of sending again.
    """

    ST_PENDING = "pending"
    ST_HELD = "held"          # refused by Tenga's own safety switch; nothing was sent
    ST_SENT = "sent"
    ST_FAILED = "failed"      # PayTrigger answered with an error
    ST_UNKNOWN = "unknown"    # the network failed after sending; a person checks before any resend
    STATUS_CHOICES = [
        (ST_PENDING, "Waiting"), (ST_HELD, "Held: live commands off"), (ST_SENT, "Sent"),
        (ST_FAILED, "Refused by PayTrigger"), (ST_UNKNOWN, "Unknown: check before resending"),
    ]

    key = models.CharField(max_length=160, unique=True)
    endpoint = models.CharField(max_length=40, db_index=True)
    imei = models.CharField(max_length=20, blank=True, db_index=True)
    contract_number = models.CharField(max_length=60, blank=True, db_index=True)
    request_body = models.JSONField(default=dict, help_text="Redacted: the API key is never stored")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=ST_PENDING, db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    response_code = models.IntegerField(null=True, blank=True)
    response_message = models.CharField(max_length=255, blank=True)
    response_data = models.JSONField(null=True, blank=True)
    reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.endpoint} {self.imei or self.contract_number} [{self.status}]"


class PayTriggerCallback(models.Model):
    """A status call from PayTrigger (section 3.5). Kept once: PayTrigger repeats until it hears 200."""

    fingerprint = models.CharField(max_length=64, unique=True)
    verified = models.BooleanField(default=False)
    notify_type = models.IntegerField(null=True, blank=True, db_index=True)
    imei = models.CharField(max_length=20, blank=True, db_index=True)
    device_tag = models.CharField(max_length=20, blank=True, db_index=True)
    order_num = models.CharField(max_length=60, blank=True, db_index=True)
    payload = models.JSONField(default=dict)
    outcome = models.CharField(max_length=60, blank=True)
    times_received = models.PositiveIntegerField(default=1)
    received_at = models.DateTimeField(default=timezone.now, db_index=True)
    last_received_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-received_at"]


class PayTriggerDevice(models.Model):
    """What PayTrigger last said about one phone, from a status read or a callback."""

    CLIENT_STATES = {0: "unregistered", 1000: "registered", 2000: "ready to activate", 3000: "active",
                     5000: "removable"}
    SERVER_STATES = {500: "enrolled", 1000: "registered", 2000: "ready to activate", 3000: "active",
                     5000: "removable"}

    imei = models.CharField(max_length=20, unique=True)
    device_tag = models.CharField(max_length=20, blank=True, db_index=True)
    order_num = models.CharField(max_length=60, blank=True, db_index=True)
    model = models.CharField(max_length=80, blank=True)
    lock_state = models.IntegerField(null=True, blank=True, help_text="Client state (3.11 lockState)")
    server_state = models.IntegerField(null=True, blank=True, help_text="Server state (3.11 serverState)")
    mobile_locked = models.BooleanField(null=True, blank=True, help_text="mobileStatus 1000 locked / 2000 unlocked")
    server_locked = models.BooleanField(null=True, blank=True, help_text="serverLockStatus 1000 / 2000")
    expiration = models.DateTimeField(null=True, blank=True)
    active_time = models.DateTimeField(null=True, blank=True)
    last_connect_time = models.DateTimeField(null=True, blank=True)
    removed_at = models.DateTimeField(null=True, blank=True)
    lock_rule_num = models.IntegerField(null=True, blank=True)
    raw = models.JSONField(default=dict)
    source = models.CharField(max_length=10, blank=True, help_text="read or callback")
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.imei} {self.device_tag}"

    @property
    def state_text(self):
        return self.SERVER_STATES.get(self.server_state, "unknown")


class PayTriggerReconciliationRun(models.Model):
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    phones_checked = models.PositiveIntegerField(default=0)
    issues_found = models.PositiveIntegerField(default=0)
    calls_used = models.PositiveIntegerField(default=0)
    error = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-started_at"]


class PayTriggerReconciliationIssue(models.Model):
    """A difference between Tenga's (Upya's) record of a contract and PayTrigger's record of the phone."""

    KIND_NOT_IN_PAYTRIGGER = "not_in_paytrigger"
    KIND_LOCKED_BUT_PAID = "locked_but_paid"
    KIND_EXPIRATION_MISMATCH = "expiration_mismatch"
    KIND_NOT_REMOVED_AFTER_PAYOFF = "not_removed_after_payoff"
    KIND_REMOVED_WHILE_OWING = "removed_while_owing"
    KIND_ORDER_MISMATCH = "order_mismatch"
    KIND_CHOICES = [
        (KIND_NOT_IN_PAYTRIGGER, "Phone not found in PayTrigger"),
        (KIND_LOCKED_BUT_PAID, "Phone locked although the customer is paid up"),
        (KIND_EXPIRATION_MISMATCH, "PayTrigger's lock date differs from Upya's"),
        (KIND_NOT_REMOVED_AFTER_PAYOFF, "Paid off but lock still on"),
        (KIND_REMOVED_WHILE_OWING, "Lock removed while the customer still owes"),
        (KIND_ORDER_MISMATCH, "PayTrigger lists another contract number"),
    ]

    run = models.ForeignKey(PayTriggerReconciliationRun, on_delete=models.CASCADE, related_name="issues")
    kind = models.CharField(max_length=30, choices=KIND_CHOICES, db_index=True)
    contract_number = models.CharField(max_length=60, db_index=True)
    imei = models.CharField(max_length=20, db_index=True)
    tenga_value = models.CharField(max_length=120, blank=True)
    paytrigger_value = models.CharField(max_length=120, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["kind", "contract_number"]
