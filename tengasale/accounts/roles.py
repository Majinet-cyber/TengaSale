"""Enterprise roles: what each job may open in HQ, where it lands, and how far it reaches.

How access is decided for an HQ page:
1. Superusers and the CEO-level check (is_ceo_or_super_admin) see everything.
2. A person with no job role at all (a legacy "HQ" account) keeps the full HQ
   access they have today, so nobody is locked out by this change.
3. Anyone holding a job role (an active RoleAssignment, or the older
   profile.staff_role) may open only the pages whose module their roles grant.
   Pages Tenga has not mapped to a module are refused (deny by default).
   With an active role chosen (role switching), only that role's modules count.

Roles live in the database (StaffRole), so new positions are made in HQ without
code changes. CATALOGUE seeds the standard ones and never overwrites a role
someone has edited.
"""
from __future__ import annotations

import re
from decimal import Decimal

from django.utils import timezone

from . import services as s

# ── Workspaces: where a role lands after signing in ─────────────────────────
WORKSPACES = {
    "hq": "hq_dashboard",
    "beam": "hq_beam",
    "finance": "hq_payment_collections",
    "risk": "hq_portfolio",
    "collections": "hq_payment_collections",
    "underwriting": "hq_underwriter_queue",
    "merchant_network": "hq_dashboard",
    "support": "support_dashboard",
    "investor": "hq_portfolio_investor_report",
    "security": "hq_security",
    "devices": "hq_devices",
    "audit": "hq_audit_trail",
}

M = s  # brevity below
EXEC = [M.MODULE_DASHBOARD, M.MODULE_BEAM, M.MODULE_ANALYTICS, M.MODULE_PORTFOLIO, M.MODULE_AUDIT_LOGS]

# (name, department, portal, workspace, read_only, modules, responsibilities)
CATALOGUE = [
    ("Founder", "Executive & Strategy", "hq", "beam", False, list(M.ALL_HQ_MODULES),
     "Owns the company. Full visibility; governs equity and senior appointments."),
    ("Board Member", "Executive & Strategy", "hq", "beam", True, [M.MODULE_BEAM, M.MODULE_PORTFOLIO, M.MODULE_ANALYTICS],
     "Oversight. Sees institution-wide performance and risk; changes nothing."),
    ("Chief Executive Officer", "Executive & Strategy", "hq", "beam", False, list(M.ALL_HQ_MODULES),
     "Runs the company. Full visibility and final escalation point."),
    ("Chief Financial Officer", "Finance", "hq", "finance", False,
     EXEC + [M.MODULE_PAYMENTS, M.MODULE_PAYOUTS, M.MODULE_COLLECTIONS, M.MODULE_VOLTS],
     "Money in and out, reconciliation sign-off, payouts, financial reporting."),
    ("Chief Operations Officer", "Operations", "hq", "beam", False,
     EXEC + [M.MODULE_APPLICATIONS, M.MODULE_UNDERWRITING, M.MODULE_MERCHANTS, M.MODULE_COLLECTIONS,
             M.MODULE_DEVICES, M.MODULE_OPERATIONS, M.MODULE_KPIS, M.MODULE_DISCIPLINE],
     "Day-to-day operations: queues, merchants, collections, devices."),
    ("Chief Technology Officer", "Technology & Product", "hq", "security", False,
     [M.MODULE_DASHBOARD, M.MODULE_BEAM, M.MODULE_TECH, M.MODULE_SECURITY, M.MODULE_SETTINGS, M.MODULE_AUDIT_LOGS,
      M.MODULE_COMMUNICATIONS, M.MODULE_DEVICES, M.MODULE_OPERATIONS],
     "Platform, integrations, security and system health."),
    ("Risk Manager", "Finance, Risk & Underwriting", "hq", "risk", False,
     [M.MODULE_DASHBOARD, M.MODULE_BEAM, M.MODULE_PORTFOLIO, M.MODULE_ANALYTICS, M.MODULE_UNDERWRITING,
      M.MODULE_APPLICATIONS, M.MODULE_FRAUD, M.MODULE_AUDIT_LOGS],
     "Portfolio quality, PAR, credit policy and underwriting rules."),
    ("Finance Manager", "Finance", "hq", "finance", False,
     [M.MODULE_DASHBOARD, M.MODULE_PAYMENTS, M.MODULE_PAYOUTS, M.MODULE_COLLECTIONS, M.MODULE_ANALYTICS, M.MODULE_PORTFOLIO],
     "Collections, reconciliation and payout approval."),
    ("Accountant", "Finance", "hq", "finance", False,
     [M.MODULE_DASHBOARD, M.MODULE_PAYMENTS, M.MODULE_PAYOUTS, M.MODULE_ANALYTICS],
     "Matches payments, prepares payouts and records; does not approve their own work."),
    ("Internal Auditor", "Legal, Compliance & Recovery", "hq", "audit", True,
     [M.MODULE_DASHBOARD, M.MODULE_AUDIT_LOGS, M.MODULE_PAYMENTS, M.MODULE_PAYOUTS, M.MODULE_PORTFOLIO,
      M.MODULE_APPLICATIONS, M.MODULE_SECURITY, M.MODULE_ANALYTICS],
     "Independent review of records and controls. Read-only everywhere."),
    ("Compliance Officer", "Legal, Compliance & Recovery", "hq", "audit", True,
     [M.MODULE_DASHBOARD, M.MODULE_AUDIT_LOGS, M.MODULE_CONTRACTS, M.MODULE_APPLICATIONS, M.MODULE_COMMUNICATIONS,
      M.MODULE_SECURITY],
     "Regulatory and consumer-protection compliance. Read-only."),
    ("Country Manager", "Operations", "hq", "beam", False,
     EXEC + [M.MODULE_APPLICATIONS, M.MODULE_MERCHANTS, M.MODULE_COLLECTIONS, M.MODULE_OPERATIONS, M.MODULE_KPIS],
     "All operations in one country."),
    ("Regional Manager", "Operations", "hq", "risk", False,
     [M.MODULE_DASHBOARD, M.MODULE_PORTFOLIO, M.MODULE_ANALYTICS, M.MODULE_MERCHANTS, M.MODULE_COLLECTIONS, M.MODULE_KPIS],
     "Performance of merchants and collections in their region."),
    ("District Manager", "Operations", "hq", "risk", False,
     [M.MODULE_DASHBOARD, M.MODULE_PORTFOLIO, M.MODULE_MERCHANTS, M.MODULE_COLLECTIONS],
     "Merchants and collections in their district."),
    ("Merchant Network Manager", "Merchant Operations & Customer Success", "hq", "merchant_network", False,
     [M.MODULE_DASHBOARD, M.MODULE_MERCHANTS, M.MODULE_MERCHANT_ADMIN, M.MODULE_SALES_LEADS, M.MODULE_KPIS, M.MODULE_PRODUCTS],
     "Recruits, trains and supports merchants."),
    ("Underwriting Manager", "Finance, Risk & Underwriting", "hq", "underwriting", False,
     [M.MODULE_DASHBOARD, M.MODULE_UNDERWRITING, M.MODULE_APPLICATIONS, M.MODULE_FRAUD, M.MODULE_KPIS, M.MODULE_ANALYTICS],
     "Runs the underwriting queue, quality and turnaround."),
    ("Underwriter", "Finance, Risk & Underwriting", "underwriter", "underwriting", False,
     [M.MODULE_UNDERWRITING, M.MODULE_APPLICATIONS],
     "Reviews and decides applications within their approval limit."),
    ("Quality Control Officer", "Finance, Risk & Underwriting", "hq", "underwriting", True,
     [M.MODULE_DASHBOARD, M.MODULE_UNDERWRITING, M.MODULE_APPLICATIONS, M.MODULE_AUDIT_LOGS],
     "Checks call recordings and decisions after the fact."),
    ("Collections Manager", "Recovery", "hq", "collections", False,
     [M.MODULE_DASHBOARD, M.MODULE_COLLECTIONS, M.MODULE_PAYMENTS, M.MODULE_PORTFOLIO, M.MODULE_DEVICES,
      M.MODULE_LEGAL_RECOVERY, M.MODULE_ANALYTICS],
     "Arrears strategy, recovery and device locking decisions."),
    ("Collections Officer", "Recovery", "hq", "collections", False,
     [M.MODULE_DASHBOARD, M.MODULE_COLLECTIONS, M.MODULE_PORTFOLIO],
     "Works the accounts that need attention."),
    ("Customer Support", "Customer Support", "support", "support", False, [M.MODULE_COMMUNICATIONS],
     "Answers customers and merchants; escalates."),
    ("Fraud Investigation Officer", "Finance, Risk & Underwriting", "hq", "risk", False,
     [M.MODULE_DASHBOARD, M.MODULE_FRAUD, M.MODULE_APPLICATIONS, M.MODULE_AUDIT_LOGS, M.MODULE_DEVICES],
     "Investigates suspicious applications, devices and payments."),
    ("Merchant Administrator", "Merchant Administration", "merchant_admin", "merchant_network", False,
     [M.MODULE_MERCHANT_ADMIN, M.MODULE_MERCHANTS, M.MODULE_KPIS],
     "Manages one merchant's agents and outlets."),
    ("Merchant Agent", "Merchant Operations & Customer Success", "merchant", "", False, [],
     "Sells and creates applications at an outlet."),
    ("Technical Support", "Technology & Product", "support", "security", False,
     [M.MODULE_TECH, M.MODULE_AUDIT_LOGS, M.MODULE_OPERATIONS],
     "Fixes technical problems for staff and merchants."),
    ("Inventory Manager", "Operations", "hq", "devices", False,
     [M.MODULE_DASHBOARD, M.MODULE_PRODUCTS, M.MODULE_DEVICES],
     "Phones, stock, products and pricing."),
    ("Investor", "Executive & Strategy", "hq", "investor", True, [M.MODULE_INVESTOR],
     "Sees the investor portfolio report only. Read-only; no customer details."),
]

# ── Which module each HQ page needs. ─────────────────────────────────────────
# Matched against "<namespaced view name> <path>", first match wins, e.g.
# "payments:settings /hq/payments/settings/". None = open to all staff (the view checks its own access).
ROUTE_MODULES = [
    (r"^staff_(dashboard|discipline_|document_pdf)|^hq_search ", None),  # a person's own scores, documents and home
    (r"/hq/payments/settings", M.MODULE_SETTINGS),
    (r"/hq/payments/collections|/hq/payments/airtel", (M.MODULE_COLLECTIONS, M.MODULE_PAYMENTS)),
    (r"^hq_stock_cash", M.MODULE_PAYMENTS),
    (r"^hq_beam_investor", (M.MODULE_INVESTOR, M.MODULE_BEAM)),
    (r"^hq_beam", M.MODULE_BEAM),
    (r"^hq_portfolio_investor_report(_alias)? ", (M.MODULE_INVESTOR, M.MODULE_PORTFOLIO)),
    (r"^hq_portfolio|^upya_(portfolio|review|contract)", M.MODULE_PORTFOLIO),
    (r"^hq_paytrigger", (M.MODULE_DEVICES, M.MODULE_OPERATIONS)),
    (r"^hq_(dashboard|shortcut|alias) |^hq ", M.MODULE_DASHBOARD),
    (r"underwriter_(queue|performance)|auto_approval|^hq_applications|call_recording|^hq_qc", M.MODULE_UNDERWRITING),
    (r"fraud", M.MODULE_FRAUD),
    (r"payment_collections|hq_collections", (M.MODULE_COLLECTIONS, M.MODULE_PAYMENTS)),
    (r"reconcil|payment_intelligence", M.MODULE_PAYMENTS),
    (r"commission|payout|batch|salar|spin|emergency", M.MODULE_PAYOUTS),
    (r"payments", M.MODULE_PAYMENTS),
    (r"products|deals|catalog", M.MODULE_PRODUCTS),
    (r"repossession|resale|legal", M.MODULE_LEGAL_RECOVERY),
    (r"device|lock", M.MODULE_DEVICES),
    (r"^hq_security|invite|invitation", M.MODULE_SECURITY),
    (r"staff_role|role_assign|^hq_users?|^hq_user_edit|people", M.MODULE_STAFF_ROLES),
    (r"communication|whatsapp|sms|notice", M.MODULE_COMMUNICATIONS),
    (r"audit", M.MODULE_AUDIT_LOGS),
    (r"report|analytics|simulation", M.MODULE_ANALYTICS),
    (r"discipline", M.MODULE_DISCIPLINE),
    (r"kpi|momentum", M.MODULE_KPIS),
    (r" /contracts/", M.MODULE_CONTRACTS),
    (r"volts", M.MODULE_VOLTS),
    (r"staff_document", M.MODULE_STAFF_DOCUMENTS),
    (r"equity|executive_signature", M.MODULE_EQUITY),
    (r"merchant", M.MODULE_MERCHANTS),
    (r"operation|safe_op|staff_dashboard|preview", M.MODULE_OPERATIONS),
    (r"upya", M.MODULE_OPERATIONS),
]
_COMPILED = [(re.compile(p), m) for p, m in ROUTE_MODULES]


def route_key(request) -> str:
    match = getattr(request, "resolver_match", None)
    return f"{(match.view_name if match else '') or ''} {request.path}"


def modules_for_route(key: str):
    """The module(s) an HQ page needs: a tuple (any one suffices), None (open to all staff), or "deny" if unmapped."""
    for pattern, module in _COMPILED:
        if pattern.search(key or ""):
            if module is None:
                return None
            return module if isinstance(module, tuple) else (module,)
    return "deny"


SELF_GUARDED_NAMESPACES = {"recommerce"}  # these workspaces check their own roles


def is_hq_route(request) -> bool:
    match = getattr(request, "resolver_match", None)
    if match and SELF_GUARDED_NAMESPACES & set(match.namespaces or []):
        return False
    name = (match.url_name if match else "") or ""
    path = request.path
    return name.startswith("hq_") or "/hq/" in path or path.startswith("/hq/")


# ── Who holds what ───────────────────────────────────────────────────────────

def active_assignments(user, now=None):
    from .models import RoleAssignment

    if not getattr(user, "is_authenticated", False):
        return []
    now = now or timezone.now()
    rows = RoleAssignment.objects.filter(user=user, revoked_at__isnull=True, starts_at__lte=now).select_related(
        "staff_role", "merchant")
    return [a for a in rows if a.ends_at is None or a.ends_at > now]


def has_job_roles(user) -> bool:
    profile = getattr(user, "profile", None)
    return bool(active_assignments(user)) or bool(profile and profile.staff_role_id)


def chosen_assignment(request):
    """The role the person switched to this session, if it is still active."""
    wanted = request.session.get("active_role_assignment") if hasattr(request, "session") else None
    if not wanted:
        return None
    return next((a for a in active_assignments(request.user) if a.pk == wanted), None)


def effective_modules(user, request=None) -> set:
    if s.is_ceo_or_super_admin(user):
        return set(s.ALL_HQ_MODULES)
    chosen = chosen_assignment(request) if request is not None else None
    if chosen:
        return set(chosen.staff_role.module_permissions or [])
    modules = set()
    profile = getattr(user, "profile", None)
    if profile and profile.staff_role_id and profile.staff_role.module_permissions:
        modules |= set(profile.staff_role.module_permissions)
    for a in active_assignments(user):
        modules |= set(a.staff_role.module_permissions or [])
    return modules


def is_read_only(user, request=None) -> bool:
    """True when every role this person is using is read-only."""
    if s.is_ceo_or_super_admin(user):
        return False
    chosen = chosen_assignment(request) if request is not None else None
    roles = [chosen.staff_role] if chosen else [a.staff_role for a in active_assignments(user)]
    profile = getattr(user, "profile", None)
    if not chosen and profile and profile.staff_role_id:
        roles.append(profile.staff_role)
    return bool(roles) and all(r.read_only for r in roles)


def may_open_hq_route(user, key: str, request=None) -> bool:
    if s.is_ceo_or_super_admin(user) or not has_job_roles(user):
        return True  # superusers, and legacy HQ accounts with no job role, keep today's access
    needed = modules_for_route(key)
    if needed is None:
        return True
    if needed == "deny":
        return False
    return bool(set(needed) & effective_modules(user, request))


def approval_limit(user):
    """Smallest approval limit across the person's active roles; None when none set."""
    limits = [a.approval_limit for a in active_assignments(user) if a.approval_limit is not None]
    return min(limits) if limits else None


def within_approval_limit(user, amount) -> bool:
    limit = approval_limit(user)
    return limit is None or Decimal(str(amount or 0)) <= limit


def landing_url_name(user):
    """Where this person's job starts, or None to keep the existing routing."""
    roles = [a.staff_role for a in active_assignments(user)]
    profile = getattr(user, "profile", None)
    if profile and profile.staff_role_id:
        roles.insert(0, profile.staff_role)
    for role in roles:
        if role.workspace in WORKSPACES:
            return WORKSPACES[role.workspace]
    return None


def seed_catalogue(StaffRole=None, Department=None):
    """Create the standard roles that do not exist yet. Never overwrites an existing role."""
    from django.utils.text import slugify

    if StaffRole is None:
        from .models import Department, StaffRole
    created = 0
    for name, department, portal, workspace, read_only, modules, responsibilities in CATALOGUE:
        if StaffRole.objects.filter(code=slugify(name)).exists() or StaffRole.objects.filter(name=name).exists():
            continue
        dept = Department.objects.filter(slug=slugify(department)).first() or Department.objects.filter(
            name=department).first() or Department.objects.create(slug=slugify(department), name=department, active=True)
        _, made = StaffRole.objects.get_or_create(
            code=slugify(name),
            defaults={"name": name, "department": dept, "portal_role": portal, "workspace": workspace,
                      "read_only": read_only, "module_permissions": list(modules),
                      "responsibilities": responsibilities, "description": responsibilities, "active": True},
        )
        created += made
    return created
