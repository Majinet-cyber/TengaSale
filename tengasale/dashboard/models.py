from django.conf import settings
from django.db import models


class Milestone(models.Model):
    """A line HQ wants to reach. Only reconciled Upya records can mark it reached."""

    SIGNED, COLLECTED, PAID_OFF, OUTSTANDING, ON_TIME = "signed", "collected", "paid_off", "outstanding", "on_time"
    METRICS = [(SIGNED, "Contracts signed"), (COLLECTED, "Cash collected so far"), (PAID_OFF, "Contracts paid off"),
               (OUTSTANDING, "Still owed by customers"), (ON_TIME, "Share not 30+ days behind")]
    WAITING, ACHIEVED, CORRECTED = "waiting", "achieved", "corrected"
    STATUSES = [(WAITING, "Not yet"), (ACHIEVED, "Reached"), (CORRECTED, "Corrected")]

    metric = models.CharField(max_length=12, choices=METRICS)
    threshold = models.DecimalField(max_digits=16, decimal_places=2)
    min_sample = models.PositiveIntegerField(default=0, help_text="Contracts needed before this can be judged")
    active = models.BooleanField(default=True)
    status = models.CharField(max_length=10, choices=STATUSES, default=WAITING)
    achieved_at = models.DateTimeField(null=True, blank=True)
    date_proven = models.BooleanField(default=False, help_text="False: the day Tenga first saw it, not the day it happened")
    observed_at = models.DateTimeField(null=True, blank=True)
    observed_value = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    metrics_version = models.PositiveSmallIntegerField(null=True, blank=True)
    corrected_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["metric", "threshold"]
        constraints = [models.UniqueConstraint(fields=["metric", "threshold"], name="one_milestone_per_line")]

    def __str__(self):
        return self.label

    @property
    def is_money(self) -> bool:
        return self.metric in (self.COLLECTED, self.OUTSTANDING)

    @property
    def label(self) -> str:
        n = int(self.threshold)
        if self.metric == self.ON_TIME:
            return f"{n}% not 30+ days behind"
        if self.is_money:
            if self.metric == self.COLLECTED and n <= 1:
                return "First payment collected"
            return f"{_short(n)} {'collected' if self.metric == self.COLLECTED else 'owed by customers'}"
        what = "signed" if self.metric == self.SIGNED else "paid off"
        return f"First contract {what}" if n == 1 else f"{n:,} contracts {what}"


def _short(n: int) -> str:
    for size, unit in ((10 ** 9, "billion"), (10 ** 6, "million")):
        if n >= size:
            return f"MWK {n / size:g} {unit}"
    return f"MWK {n:,}"


class BeamVisit(models.Model):
    """How far one person has seen. Private to them; moves forward only."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="beam_visit")
    seen_until = models.DateTimeField()
    collected = models.DecimalField(max_digits=16, decimal_places=2, default=0, help_text="All cash up to seen_until, as it stood then")
    updated_at = models.DateTimeField(auto_now=True)


class CashOut(models.Model):
    """Money taken out of the collections account. Cancelled with a reason, never deleted."""

    STOCK, RUNNING, PAY, OTHER = "stock", "running", "pay", "other"
    PURPOSES = [(STOCK, "Stock (phones)"), (RUNNING, "Running costs"), (PAY, "Salaries and commissions"), (OTHER, "Other")]

    taken_on = models.DateField()
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    returned = models.DecimalField(max_digits=14, decimal_places=2, default=0, help_text="Put back into the account")
    purpose = models.CharField(max_length=10, choices=PURPOSES, default=STOCK)
    supplier = models.CharField(max_length=120, blank=True)
    reference = models.CharField(max_length=120, blank=True, help_text="Receipt or transfer number")
    note = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    cancel_reason = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-taken_on", "-pk"]

    @property
    def spent(self):
        return self.amount - self.returned

    @property
    def listed(self):
        return sum((line.total for line in self.lines.all()), 0)

    @property
    def unexplained(self):
        """Stock money that no phone and no returned cash accounts for."""
        return self.spent - self.listed


class CashOutLine(models.Model):
    cash_out = models.ForeignKey(CashOut, on_delete=models.CASCADE, related_name="lines")
    phone = models.CharField(max_length=160)
    quantity = models.PositiveIntegerField()
    unit_cost = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        ordering = ["pk"]

    @property
    def total(self):
        return self.unit_cost * self.quantity


class CashCount(models.Model):
    """The real balance of the account at the end of one day, typed in by a person."""

    day = models.DateField(unique=True)
    balance = models.DecimalField(max_digits=14, decimal_places=2)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-day"]
