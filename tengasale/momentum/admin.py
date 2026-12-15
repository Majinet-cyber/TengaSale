from django.contrib import admin

from .models import MomentumAchievement, MomentumEvent, MomentumRules

admin.site.register(MomentumRules)


class ReadOnly(admin.ModelAdmin):
    """Awards come from verified records; nobody types them in."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(MomentumEvent)
class MomentumEventAdmin(ReadOnly):
    list_display = ("user", "kind", "points", "occurred_at", "voided_at")
    list_filter = ("kind",)


@admin.register(MomentumAchievement)
class MomentumAchievementAdmin(ReadOnly):
    list_display = ("user", "key", "earned_at")
