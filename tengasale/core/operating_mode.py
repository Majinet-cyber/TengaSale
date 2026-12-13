"""Server-controlled operating mode for Tenga.

There is exactly one place that decides whether this deployment runs the
local demo lifecycle or the connected (Upya-authoritative) lifecycle. No
request parameter, cookie or browser switch can change it.
"""

from django.conf import settings
from django.core.checks import Error, Warning, register

DEMO = "demo"
CONNECTED = "connected"
VALID_MODES = (DEMO, CONNECTED)


def _upya_flags():
    return {
        "UPYA_ENABLED": bool(getattr(settings, "UPYA_ENABLED", False)),
        "ENABLE_UPYA": bool(getattr(settings, "ENABLE_UPYA", False)),
    }


def current_mode() -> str:
    explicit = str(getattr(settings, "TENGA_OPERATING_MODE", "") or "").strip().lower()
    if explicit in VALID_MODES:
        return explicit
    # Conservative derivation: an existing deployment that already turned on
    # any Upya flag is never silently downgraded to demo because a key is missing.
    return CONNECTED if any(_upya_flags().values()) else DEMO


def is_demo() -> bool:
    return current_mode() == DEMO


def is_connected() -> bool:
    return current_mode() == CONNECTED


def upya_writes_allowed() -> bool:
    """Outbound Upya writes need connected mode AND the explicit write flag."""
    return is_connected() and bool(getattr(settings, "UPYA_WRITES_ENABLED", False))


def imei_provider_allowed() -> bool:
    """Paid IMEI lookups need connected mode, explicit enablement and full config."""
    return (
        is_connected()
        and bool(getattr(settings, "IMEI_PROVIDER_LOOKUPS_ENABLED", False))
        and bool(getattr(settings, "IMEI_CHECK_API_KEY", ""))
        and bool(getattr(settings, "IMEI_CHECK_SERVICE_ID", ""))
    )


def imei_model_lookup_allowed() -> bool:
    """IMEICheck model lookup: connected mode, explicit flag and its own key."""
    return (
        is_connected()
        and bool(getattr(settings, "IMEI_MODEL_LOOKUP_ENABLED", False))
        and bool(getattr(settings, "IMEI_MODEL_LOOKUP_KEY", ""))
    )


@register()
def operating_mode_checks(app_configs, **kwargs):
    issues = []
    explicit = str(getattr(settings, "TENGA_OPERATING_MODE", "") or "").strip().lower()
    flags = _upya_flags()
    if explicit and explicit not in VALID_MODES:
        issues.append(Error(
            "TENGA_OPERATING_MODE must be 'demo' or 'connected'.", id="core.E101",
        ))
    if explicit == DEMO and any(flags.values()):
        issues.append(Error(
            "TENGA_OPERATING_MODE=demo conflicts with an enabled Upya flag "
            "(UPYA_ENABLED / ENABLE_UPYA). Choose one mode.",
            id="core.E102",
        ))
    if explicit == DEMO and getattr(settings, "UPYA_WRITES_ENABLED", False):
        issues.append(Error("UPYA_WRITES_ENABLED cannot be on in demo mode.", id="core.E103"))
    if flags["UPYA_ENABLED"] != flags["ENABLE_UPYA"]:
        issues.append(Warning(
            "UPYA_ENABLED and ENABLE_UPYA disagree. ENABLE_UPYA gates the device-lock "
            "adapter; UPYA_ENABLED has no other callers. Set both the same.",
            id="core.W101",
        ))
    if getattr(settings, "IMEI_PROVIDER_LOOKUPS_ENABLED", False) and not getattr(settings, "IMEI_CHECK_SERVICE_ID", ""):
        issues.append(Warning(
            "IMEI provider lookups are enabled without IMEI_CHECK_SERVICE_ID; lookups stay off.",
            id="core.W102",
        ))
    return issues
