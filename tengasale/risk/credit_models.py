"""Credit policy versions, automation control and the record of every automated assessment."""
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone

PERCENT = [MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("100"))]


class CreditPolicy(models.Model):
    """The limits HQ has decided. Tenga never fills in a number HQ has not set."""

    DRAFT, PUBLISHED, RETIRED = "draft", "published", "retired"
    STATUS_CHOICES = [(DRAFT, "Draft"), (PUBLISHED, "Published"), (RETIRED, "Retired")]
    INCOME_VERIFIED, INCOME_DECLARED = "verified", "declared"
    INCOME_CHOICES = [
        (INCOME_VERIFIED, "Income confirmed by a person"),
        (INCOME_DECLARED, "Income the customer declared"),
    ]

    version = models.PositiveIntegerField(unique=True)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=DRAFT, db_index=True)
    income_basis = models.CharField(max_length=12, choices=INCOME_CHOICES, default=INCOME_VERIFIED)
    max_repayment_percent = models.DecimalField(
        "Repayments as a share of income, at most %", max_digits=5, decimal_places=2, null=True, blank=True, validators=PERCENT)
    min_deposit_percent = models.DecimalField(
        "Deposit, at least %", max_digits=5, decimal_places=2, null=True, blank=True, validators=PERCENT)
    max_contract_value = models.DecimalField(
        "One contract, at most MWK", max_digits=14, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(1)])
    max_customer_exposure = models.DecimalField(
        "One customer in total, at most MWK", max_digits=14, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(1)])
    max_days_late = models.PositiveIntegerField("Days late on any Tenga contract, at most", null=True, blank=True)
    eligible_brands = models.ManyToManyField("deals.DeviceBrand", blank=True, related_name="+")
    note = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    published_at = models.DateTimeField(null=True, blank=True)
    published_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    LIMITS = ("max_repayment_percent", "min_deposit_percent", "max_contract_value", "max_customer_exposure", "max_days_late")

    class Meta:
        ordering = ["-version"]

    def __str__(self):
        return f"Credit policy v{self.version}"

    def missing(self) -> list[str]:
        out = [str(self._meta.get_field(f).verbose_name) for f in self.LIMITS if getattr(self, f) is None]
        if not self.eligible_brands.exists():
            out.append("Phone brands that qualify")
        return out

    def save(self, *args, **kwargs):
        if self.pk:
            stored = type(self).objects.filter(pk=self.pk).values("status", "income_basis", *self.LIMITS).first()
            if stored and stored["status"] != self.DRAFT and any(
                    stored[f] != getattr(self, f) for f in ("income_basis", *self.LIMITS)):
                raise ValidationError("A published credit policy cannot be changed. Create a new version.")
        super().save(*args, **kwargs)


class AutomationControl(models.Model):
    """One row. Read on every submission, so changes apply at once with no redeploy."""

    MANUAL, SHADOW, LIVE = "manual", "shadow", "live"
    MODES = [(MANUAL, "Manual"), (SHADOW, "Shadow"), (LIVE, "Live")]

    mode = models.CharField(max_length=10, choices=MODES, default=SHADOW)
    routing_percent = models.PositiveSmallIntegerField(default=70, validators=[MaxValueValidator(100)])
    paused = models.BooleanField(default=False)
    daily_approval_limit = models.PositiveIntegerField("Automatic approvals a day, at most", null=True, blank=True)
    daily_value_limit = models.DecimalField(
        "Automatic approvals a day, at most MWK", max_digits=16, decimal_places=2, null=True, blank=True)
    portfolio_limit = models.DecimalField(
        "All open automatic contracts, at most MWK", max_digits=18, decimal_places=2, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    LIMITS = ("daily_approval_limit", "daily_value_limit", "portfolio_limit")

    @classmethod
    def current(cls, lock=False):
        cls.objects.get_or_create(pk=1)
        qs = cls.objects.select_for_update() if lock else cls.objects
        return qs.get(pk=1)

    def snapshot(self) -> dict:
        return {"mode": self.mode, "routing_percent": self.routing_percent, "paused": self.paused,
                **{f: (str(getattr(self, f)) if getattr(self, f) is not None else None) for f in self.LIMITS}}


class AutomationChange(models.Model):
    """Who changed the automation, when, why, and what it was before. Never edited."""

    changed_at = models.DateTimeField(default=timezone.now, db_index=True)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    what = models.CharField(max_length=80)
    reason = models.CharField(max_length=255, blank=True)
    before = models.JSONField(default=dict)
    after = models.JSONField(default=dict)

    class Meta:
        ordering = ["-changed_at", "-pk"]


class AutomatedAssessment(models.Model):
    """What the policy concluded about one submission. Written once and never changed.

    "refer" means a person must decide. The engine has no "declined" result.
    """

    MEETS, REFER, NOT_ASSESSED = "meets", "refer", "not_assessed"
    RESULTS = [(MEETS, "Meets policy"), (REFER, "Needs a person"), (NOT_ASSESSED, "Manual route")]

    application = models.ForeignKey("applications.FinancingApplication", on_delete=models.PROTECT, related_name="automated_assessments")
    submission = models.CharField(max_length=40, help_text="submitted_at of the submission this answers")
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    mode = models.CharField(max_length=10, choices=AutomationControl.MODES)
    routing_percent = models.PositiveSmallIntegerField()
    bucket = models.PositiveSmallIntegerField(help_text="0-99, fixed by the application number")
    automatic_route = models.BooleanField(default=False)
    policy = models.ForeignKey(CreditPolicy, on_delete=models.PROTECT, null=True, related_name="assessments")
    result = models.CharField(max_length=14, choices=RESULTS)
    reason = models.CharField(max_length=255, blank=True)
    checks = models.JSONField(default=list)
    amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    approved_automatically = models.BooleanField(default=False)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["application", "submission"], name="one_assessment_per_submission")]

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("An automated assessment is a record and cannot be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("An automated assessment is a record and cannot be deleted.")
