from django.contrib import admin

from .models import (PayTriggerCallback, PayTriggerCommand, PayTriggerDevice, PayTriggerReconciliationIssue,
                     PayTriggerReconciliationRun)


class ReadOnly(admin.ModelAdmin):
    """An audit record: seen, never edited by hand."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PayTriggerCommand)
class CommandAdmin(ReadOnly):
    list_display = ("created_at", "endpoint", "contract_number", "imei", "status", "response_code", "response_message")
    list_filter = ("status", "endpoint")
    search_fields = ("imei", "contract_number", "key")


@admin.register(PayTriggerCallback)
class CallbackAdmin(ReadOnly):
    list_display = ("received_at", "notify_type", "imei", "device_tag", "verified", "outcome", "times_received")
    list_filter = ("verified", "notify_type")
    search_fields = ("imei", "device_tag", "order_num")


@admin.register(PayTriggerDevice)
class DeviceAdmin(ReadOnly):
    list_display = ("imei", "device_tag", "order_num", "server_state", "mobile_locked", "expiration", "source", "updated_at")
    search_fields = ("imei", "device_tag", "order_num")


class IssueInline(admin.TabularInline):
    model = PayTriggerReconciliationIssue
    extra = 0
    can_delete = False
    readonly_fields = ("kind", "contract_number", "imei", "tenga_value", "paytrigger_value", "resolved_at")


@admin.register(PayTriggerReconciliationRun)
class RunAdmin(ReadOnly):
    list_display = ("started_at", "phones_checked", "issues_found", "calls_used", "error")
    inlines = [IssueInline]
