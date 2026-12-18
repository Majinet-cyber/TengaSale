from django.conf import settings
from django.templatetags.static import static

from accounts.utils import get_tengasale_role


# HQ rail: which section a page belongs to, so child pages keep their parent selected.
HQ_SECTIONS = {
    "security": {"hq_security"},
    "home": {"hq_dashboard"},
    "cases": {"hq_applications", "hq_underwriter_queue", "hq_auto_approval", "application_detail", "hq_application_detail"},
    "collections": {"hq_payment_collections", "hq_reconciliation", "hq_payment_intelligence"},
    "portfolio": {"hq_portfolio", "hq_portfolio_investor_report", "upya_portfolio", "upya_health"},
    "devices": {"hq_devices", "hq_lock_centre", "hq_repossession_resale"},
    "products": {"hq_products", "hq_product_edit", "hq_deals"},
    "people": {"hq_users", "hq_user_edit", "hq_staff_roles"},
    "communications": {"hq_communications", "hq_whatsapp_bot", "hq_operational_notices"},
    "reports": {"hq_reports", "hq_sales_analytics"},
}


def hq_section_for(url_name):
    if not url_name:
        return ""
    for section, names in HQ_SECTIONS.items():
        if url_name in names:
            return section
    return "more"


# Merchant navigation: child pages keep their section selected.
MERCHANT_SECTIONS = {
    "home": {"merchant_dashboard"},
    "deals": {"all_deals"},
    "customers": {"merchant_portfolio", "contract_detail"},
    "earnings": {"earnings_home", "merchant_leaderboard", "spin_rewards", "payments_home", "earnings_unlock"},
    "momentum": {"momentum"},
    "applications": {"all_applications", "active_applications", "pending_applications", "needs_edit_applications",
                     "approved_applications", "completed_applications", "rejected_applications", "application_detail",
                     "new_application", "edit_customer_details", "choose_device", "kyc_capture", "didit_verification",
                     "location_details", "work_details", "signature", "application_review", "capture_imei",
                     "application_submitted", "application_corrections", "contract_progress", "contract_complete"},
}
# Top bar title when a view does not set page_heading itself.
PAGE_HEADINGS = {
    **dict.fromkeys(("edit_customer_details", "choose_device", "kyc_capture", "didit_verification", "location_details",
                     "work_details", "signature", "application_review"), "New application"),
    "application_detail": "Application", "application_submitted": "Application", "application_corrections": "Follow-up",
    "capture_imei": "Match the phone", "contract_detail": "Contract", "spin_rewards": "Rewards",
    "merchant_leaderboard": "Leaderboard", "all_applications": "Applications",
}


def merchant_section_for(url_name):
    return next((section for section, names in MERCHANT_SECTIONS.items() if url_name in names), "")


def _release():
    from core.release import current
    return current()


def tengasale_support(request):
    unread_notification_count = 0
    if request.user.is_authenticated:
        try:
            from notifications.models import Notification
            unread_notification_count = Notification.unread_count_for(request.user)
        except Exception:
            pass

    url_name = getattr(getattr(request, "resolver_match", None), "url_name", "")
    return {
        "page_heading": PAGE_HEADINGS.get(url_name, ""),
        "tenga_motto": settings.TENGA_MOTTO,
        "tengasale_whatsapp_link": settings.TENGASALE_WHATSAPP_LINK,
        "tengasale_whatsapp_number": settings.TENGASALE_WHATSAPP_NUMBER,
        "tenga_support_email": settings.TENGA_SUPPORT_EMAIL,
        "current_tengasale_role": get_tengasale_role(request.user),
        "current_user_is_hq": get_tengasale_role(request.user) == "hq",
        "current_user_can_use_django_admin": request.user.is_authenticated
        and (request.user.is_staff or request.user.is_superuser),
        "unread_notification_count": unread_notification_count,
        "merchant_section": merchant_section_for(getattr(getattr(request, "resolver_match", None), "url_name", "")),
        "hq_section": hq_section_for(getattr(getattr(request, "resolver_match", None), "url_name", "")),
        # Serving release (repository VERSION + deployed commit), never a database row.
        "app_version": _release()["version"],
        "app_build": _release()["build"],
        "app_release_has_notes": bool(_release()["notes"]),
        # Brand logo assets — always True since files are committed to static/
        "tengasale_logo_exists": True,
        # Full wordmark image — used in authenticated app topbars
        "tengasale_logo_full_url": static("images/brand/tengasale-logo-full.png"),
        # Large TS brand/marketing image — public landing page brand showcase only
        "tengasale_brand_image_url": static("images/Tenga.png"),
        # Small logo mark — compact logo for app headers, NOT the 13MB image
        "tengasale_logo_mark_url": static("images/Tenga.png"),
        # Small 40×40 compact app icon — used in sales/portal app headers
        "tengasale_app_icon_url": static("images/Tenga.png"),
    }


def after_hours_notice(request):
    """Top-of-page notice for merchants and reviewers, only when actually closed."""
    user = getattr(request, "user", None)
    if not (user and user.is_authenticated):
        return {}
    try:
        from accounts.utils import is_merchant, is_underwriter
        from core.business_hours import after_hours_notice as notice

        if not (is_merchant(user) or is_underwriter(user)):
            return {}
        return {"after_hours_top_notice": notice() if is_merchant(user) else notice(reviewer=True)}
    except Exception:
        return {}
