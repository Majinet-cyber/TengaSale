"""Commission plans (versioned, published by HQ) and the commission ledger.

Rules:
- A plan applies only once HQ publishes it, and only to events from its start date.
- Publishing a change makes a new version; earlier versions stay, and every
  ledger entry keeps a copy of the terms it was calculated under.
- Ledger entries are never edited or deleted. Amount, beneficiary, contract and
  terms are fixed at creation; a correction is a new adjustment or reversal
  entry with a reason. Status moves are logged in CommissionEntryChange.
- One entry per (event, contract, beneficiary, plan): retried webhooks or a
  second activation never pay twice.
"""
from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


class CommissionPlan(models.Model):
    FOR_MERCHANT = "merchant"
    FOR_UNDERWRITER = "underwriter"
    FOR_SUPERVISOR = "merchant_supervisor"
    FOR_AGENT = "merchant_agent"
    BENEFICIARY_CHOICES = [
        (FOR_MERCHANT, "Merchants"),
        (FOR_UNDERWRITER, "Underwriters"),
        (FOR_SUPERVISOR, "Merchant supervisors"),
        (FOR_AGENT, "Merchant agents"),
    ]
    # Supervisors and agents join once they are linked to contracts, so no plan can be made that pays nobody.
    LIVE_TYPES = [c for c in BENEFICIARY_CHOICES if c[0] in ("merchant", "underwriter")]
    STATUS_DRAFT = "draft"
    STATUS_PUBLISHED = "published"
    STATUS_RETIRED = "retired"
    STATUS_CHOICES = [(STATUS_DRAFT, "Draft"), (STATUS_PUBLISHED, "Published"), (STATUS_RETIRED, "Retired")]
    SCHEDULE_MONTHLY = "monthly"
    SCHEDULE_WEEKLY = "weekly"
    SCHEDULE_MANUAL = "manual"
    SCHEDULE_CHOICES = [(SCHEDULE_MONTHLY, "Monthly"), (SCHEDULE_WEEKLY, "Weekly"), (SCHEDULE_MANUAL, "When HQ runs a payout")]

    code = models.SlugField(max_length=60, help_text="Same code across versions of one plan.")
    version = models.PositiveIntegerField(default=1)
    name = models.CharField(max_length=120)
    beneficiary_type = models.CharField(max_length=30, choices=BENEFICIARY_CHOICES)
    beneficiary = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="personal_commission_plans",
        help_text="Leave empty for everyone of this type; set for a person-specific arrangement.")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_DRAFT)
    effective_from = models.DateField(default=timezone.localdate)
    effective_to = models.DateField(null=True, blank=True)
    payout_schedule = models.CharField(max_length=20, choices=SCHEDULE_CHOICES, default=SCHEDULE_MONTHLY)
    payout_day = models.PositiveSmallIntegerField(default=25, help_text="Day of month (monthly) or weekday 1-7 (weekly).")
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    published_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["beneficiary_type", "code", "-version"]
        constraints = [models.UniqueConstraint(fields=["code", "version"], name="commission_plan_code_version")]
        indexes = [models.Index(fields=["beneficiary_type", "status"])]

    def __str__(self):
        return f"{self.name} v{self.version}"

    @property
    def is_editable(self):
        return self.status == self.STATUS_DRAFT

    def covers(self, day) -> bool:
        return self.effective_from <= day and (self.effective_to is None or day <= self.effective_to)


class CommissionRule(models.Model):
    EVENT_ACTIVATION = "activation"
    EVENT_COLLECTION_MILESTONE = "collection_milestone"
    EVENT_QA_PASSED = "qa_passed"
    EVENT_APPROVAL = "approval"
    EVENT_CHOICES = [
        (EVENT_ACTIVATION, "Contract activated (deposit confirmed)"),
        (EVENT_COLLECTION_MILESTONE, "Collection milestone reached"),
        (EVENT_QA_PASSED, "Quality review passed"),
        (EVENT_APPROVAL, "Application approved"),
    ]
    # Offered to HQ today. Quality review and approval join when those events are recorded for real.
    LIVE_EVENTS = [c for c in EVENT_CHOICES if c[0] in ("activation", "collection_milestone")]
    METHOD_FIXED = "fixed"
    METHOD_PERCENT = "percent"
    METHOD_CHOICES = [(METHOD_FIXED, "Fixed MWK amount"), (METHOD_PERCENT, "Percentage")]
    BASIS_SELLING_PRICE = "selling_price"
    BASIS_PRINCIPAL = "principal"
    BASIS_CONTRACT_VALUE = "contract_value"
    BASIS_COLLECTIONS = "confirmed_collections"
    BASIS_CHOICES = [
        (BASIS_SELLING_PRICE, "Device selling price"),
        (BASIS_PRINCIPAL, "Principal financed (price minus deposit)"),
        (BASIS_CONTRACT_VALUE, "Total contract value"),
        (BASIS_COLLECTIONS, "Payments confirmed so far"),
    ]

    plan = models.ForeignKey(CommissionPlan, on_delete=models.CASCADE, related_name="rules")
    event = models.CharField(max_length=30, choices=EVENT_CHOICES, default=EVENT_ACTIVATION)
    method = models.CharField(max_length=10, choices=METHOD_CHOICES, default=METHOD_FIXED)
    fixed_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    percent = models.DecimalField(max_digits=7, decimal_places=4, default=Decimal("0"), help_text="5 means 5%.")
    basis = models.CharField(max_length=30, choices=BASIS_CHOICES, blank=True)
    product_contains = models.CharField(max_length=120, blank=True, help_text="Only devices whose name contains this.")
    deposit_min_percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    deposit_max_percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    milestone_percent = models.DecimalField(
        max_digits=5, decimal_places=2, null=True, blank=True, help_text="Collection milestone: % of contract value paid.")
    vesting_days = models.PositiveIntegerField(default=0, help_text="Days after the event before it counts as earned.")
    payable_min_paid_percent = models.DecimalField(
        max_digits=5, decimal_places=2, null=True, blank=True,
        help_text="Becomes payable only once this % of the contract value is paid.")
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["plan", "order", "id"]

    def clean(self):
        if self.method == self.METHOD_PERCENT:
            if not self.basis:
                raise ValidationError("Choose what the percentage is calculated on.")
            if self.percent <= 0 or self.percent > 100:
                raise ValidationError("Percentage must be above 0 and at most 100.")
        elif self.fixed_amount <= 0:
            raise ValidationError("Fixed amount must be above zero.")
        if self.event == self.EVENT_COLLECTION_MILESTONE and not self.milestone_percent:
            raise ValidationError("Set the collection milestone percentage.")


class CommissionEntry(models.Model):
    STATUS_PENDING = "pending"
    STATUS_EARNED = "earned"
    STATUS_PAYABLE = "payable"
    STATUS_PAID = "paid"
    STATUS_ON_HOLD = "on_hold"
    STATUS_REVERSED = "reversed"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"), (STATUS_EARNED, "Earned"), (STATUS_PAYABLE, "Payable"),
        (STATUS_PAID, "Paid"), (STATUS_ON_HOLD, "On hold"), (STATUS_REVERSED, "Reversed"),
    ]
    KIND_EARNING = "earning"
    KIND_ADJUSTMENT = "adjustment"
    KIND_REVERSAL = "reversal"
    KIND_CHOICES = [(KIND_EARNING, "Earning"), (KIND_ADJUSTMENT, "Adjustment"), (KIND_REVERSAL, "Reversal")]
    FIXED_FIELDS = ("beneficiary_id", "amount", "base_amount", "basis", "contract_id", "plan_id", "rule_id",
                    "plan_version", "event", "kind", "idempotency_key", "terms", "adjusts_id")

    beneficiary = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="commission_entries")
    plan = models.ForeignKey(CommissionPlan, null=True, blank=True, on_delete=models.PROTECT, related_name="entries")
    rule = models.ForeignKey(CommissionRule, null=True, blank=True, on_delete=models.PROTECT, related_name="entries")
    plan_version = models.PositiveIntegerField(default=0)
    contract = models.ForeignKey("portal.PaymentContract", null=True, blank=True, on_delete=models.PROTECT,
                                 related_name="commission_entries")
    event = models.CharField(max_length=30, blank=True)
    kind = models.CharField(max_length=12, choices=KIND_CHOICES, default=KIND_EARNING)
    idempotency_key = models.CharField(max_length=160, unique=True)
    base_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    basis = models.CharField(max_length=30, blank=True)
    amount = models.DecimalField(max_digits=14, decimal_places=2, help_text="Negative for reversals and deductions.")
    terms = models.JSONField(default=dict, help_text="Copy of the plan terms used, kept forever.")
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_PENDING)
    explanation = models.CharField(max_length=255, blank=True)
    event_at = models.DateTimeField(default=timezone.now)
    earned_on = models.DateField(null=True, blank=True, help_text="Vesting date.")
    payable_min_paid_percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    payment_reference = models.CharField(max_length=120, blank=True)
    adjusts = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="corrections")
    reason = models.TextField(blank=True)
    supporting_reference = models.CharField(max_length=120, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-event_at", "-id"]
        indexes = [models.Index(fields=["beneficiary", "status"]), models.Index(fields=["contract", "event"])]

    def __str__(self):
        return f"{self.beneficiary} {self.amount} {self.status}"

    def save(self, *args, **kwargs):
        if self.pk:
            before = type(self).objects.filter(pk=self.pk).values(*self.FIXED_FIELDS).first()
            if before and any(before[f] != getattr(self, f) for f in self.FIXED_FIELDS):
                raise ValidationError("Commission entries cannot be changed. Record an adjustment or reversal.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Commission entries cannot be deleted. Record a reversal.")


class CommissionEntryChange(models.Model):
    entry = models.ForeignKey(CommissionEntry, on_delete=models.PROTECT, related_name="changes")
    from_status = models.CharField(max_length=12)
    to_status = models.CharField(max_length=12)
    reason = models.CharField(max_length=255, blank=True)
    reference = models.CharField(max_length=120, blank=True)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    changed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["changed_at", "id"]
