"""Tenga Momentum: recognition for responsible, verified financing.

Points are not money and never create a payable amount. They come only from
records the server has confirmed (see services.py).
"""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


def default_levels():
    return [
        {"name": "Explorer", "points": 0},
        {"name": "Growth Partner", "points": 500},
        {"name": "Trusted Partner", "points": 1500},
        {"name": "Momentum Partner", "points": 4000},
        {"name": "Tenga Pioneer", "points": 10000},
    ]


class MomentumRules(models.Model):
    """One row, edited by HQ."""

    is_enabled = models.BooleanField(default=True)
    activation_points = models.PositiveIntegerField(default=100)
    clean_application_points = models.PositiveIntegerField(default=30)
    completed_contract_points = models.PositiveIntegerField(default=80)
    weekly_goal = models.PositiveIntegerField(default=3, help_text="Verified activations a week")
    monthly_goal = models.PositiveIntegerField(default=10, help_text="Verified activations a month")
    levels = models.JSONField(default=default_levels)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = verbose_name_plural = "Momentum rules"

    def clean(self):
        rows = self.levels or []
        points = [row.get("points") for row in rows if isinstance(row, dict)]
        if len(points) != len(rows) or not rows or any(not isinstance(p, int) or p < 0 for p in points):
            raise ValidationError({"levels": "Every level needs a name and a points total."})
        if points[0] != 0 or any(a >= b for a, b in zip(points, points[1:])):
            raise ValidationError({"levels": "The first level starts at 0 and each level needs more points than the one before."})

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def current(cls):
        return cls.objects.filter(pk=1).first() or cls()


class MomentumEvent(models.Model):
    KIND_ACTIVATION = "activation"
    KIND_CLEAN = "clean_application"
    KIND_COMPLETED = "completed_contract"
    KIND_CHOICES = [
        (KIND_ACTIVATION, "Phone activated"),
        (KIND_CLEAN, "Approved with no corrections"),
        (KIND_COMPLETED, "Customer finished paying"),
    ]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="momentum_events")
    application = models.ForeignKey("applications.FinancingApplication", on_delete=models.CASCADE, related_name="momentum_events")
    kind = models.CharField(max_length=30, choices=KIND_CHOICES)
    points = models.PositiveIntegerField()
    occurred_at = models.DateTimeField()
    voided_at = models.DateTimeField(null=True, blank=True, help_text="Set when the underlying record stops being valid")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-occurred_at", "-id"]
        constraints = [models.UniqueConstraint(fields=["application", "kind"], name="momentum_one_award_per_record")]
        indexes = [models.Index(fields=["user", "voided_at", "occurred_at"], name="momentum_user_live_idx")]

    def __str__(self):
        return f"{self.user_id} {self.kind} {self.points}"


class MomentumAchievement(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="momentum_achievements")
    key = models.CharField(max_length=40)
    earned_at = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "key"], name="momentum_achievement_once")]

    def __str__(self):
        return f"{self.user_id} {self.key}"
