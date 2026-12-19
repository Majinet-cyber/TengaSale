"""The eight HQ sections, their pages, and which section each page belongs to.

One list drives the desktop sidebar. A page a person may not open is never listed
(the server check in accounts.role_middleware is the control, this only hides links).
"""
from django.urls import reverse

# key, label, icon, [(page label, url name, modules that may open it)], other url names in the section
SECTIONS = [
    ("home", "Overview", "house", [("Overview", "hq_dashboard", ("dashboard",))], ()),
    ("beam", "Tenga Beam", "broadcast", [("Tenga Beam", "hq_beam", ("beam",))], ("hq_beam_milestones",)),
    ("cases", "Credit", "layers", [
        ("Applications", "hq_applications", ("underwriting",)),
        ("Underwriters", "hq_underwriter_queue", ("underwriting",)),
        ("Credit automation", "hq_auto_approval", ("underwriting",)),
        ("Quality checks", "hq_call_recording_qc", ("underwriting",)),
        ("Risk and fraud", "hq_fraud_checks", ("fraud",)),
    ], ("application_detail", "hq_application_detail", "hq_underwriter_performance")),
    ("portfolio", "Portfolio", "bar-chart", [
        ("Contracts", "hq_portfolio", ("portfolio",)),
        ("Portfolio figures", "upya_portfolio", ("portfolio",)),
        ("Review contracts", "upya_review", ("portfolio",)),
        ("Reports", "hq_reports", ("analytics",)),
    ], ("hq_portfolio_investor_report", "hq_sales_analytics", "upya_contract")),
    ("finance", "Finance", "wallet2", [
        ("Collections", "hq_payment_collections", ("collections", "payments")),
        ("Stock and cash", "hq_stock_cash", ("payments",)),
        ("Commission plans", "hq_commission_plans", ("payouts",)),
        ("Commission ledger", "hq_commission_entries", ("payouts",)),
        ("Merchant payouts", "hq_merchant_payouts", ("payouts",)),
    ], ("hq_stock_cash_out", "hq_reconciliation", "hq_payment_intelligence", "hq_commission_plan", "hq_commissions", "hq_commission_ledger", "hq_staff_payouts",
        "hq_emergency_payouts", "hq_payout_approvals")),
    ("people", "People", "people", [
        ("People", "hq_users", ("staff_roles",)),
        ("Roles", "hq_role_assignments", ("staff_roles",)),
    ], ("hq_user_edit", "hq_staff_roles", "hq_merchant_agreements")),
    ("devices", "Devices", "phone", [
        ("Devices", "hq_devices", ("devices",)),
        ("Products and pricing", "hq_products", ("products",)),
    ], ("hq_lock_centre", "hq_repossession_resale", "hq_product_edit", "hq_deals")),
    ("integrations", "Integrations", "link-45deg", [
        ("Upya", "upya_health", ("operations",)),
        ("Contracts to Upya", "upya_outbox", ("operations",)),
        ("Phones and deals", "upya_phone_links", ("operations",)),
        ("PayTrigger", "hq_paytrigger", ("devices", "operations")),
        ("Messages", "hq_communications", ("communications",)),
    ], ("hq_whatsapp_bot", "hq_operational_notices")),
    ("settings", "Settings", "gear", [
        ("Security", "hq_security", ("security",)),
        ("Audit trail", "hq_audit_trail", ("audit_logs",)),
    ], ()),
]


def section_for(url_name: str) -> str:
    if not url_name:
        return ""
    for key, _label, _icon, pages, others in SECTIONS:
        if url_name in others or any(url_name == name for _l, name, _m in pages):
            return key
    return "more"


def build(url_name: str, can) -> list[dict]:
    """Sections this person can use. Each opens its first allowed page; the open one lists its pages."""
    current, out = section_for(url_name), []
    for key, label, icon, pages, _others in SECTIONS:
        allowed = [(text, name) for text, name, modules in pages if any(can[m] for m in modules)]
        if not allowed:
            continue
        active = key == current
        out.append({"key": key, "label": label, "icon": icon, "url": reverse(allowed[0][1]), "active": active,
                    "pages": [{"label": text, "url": reverse(name), "active": name == url_name} for text, name in allowed]
                    if active and len(allowed) > 1 else []})
    return out
