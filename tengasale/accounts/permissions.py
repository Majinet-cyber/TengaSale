"""Who may change whom. HQ staff manage ordinary accounts; only security
admins (active superusers) may grant HQ-level roles or touch HQ and
superuser accounts. Enforced on the server for every write."""
from __future__ import annotations

PRIVILEGED_ROLES = frozenset({"hq", "recommerce_hq"})


def is_security_admin(user) -> bool:
    return bool(getattr(user, "is_authenticated", False) and user.is_active and user.is_superuser)


def is_privileged_account(user) -> bool:
    from .forms import user_role_code

    return bool(user.is_superuser or user.is_staff or user_role_code(user) in PRIVILEGED_ROLES)


def can_assign_role(actor, role: str) -> bool:
    from .utils import is_hq

    if role in PRIVILEGED_ROLES:
        return is_security_admin(actor)
    return is_security_admin(actor) or is_hq(actor)


def can_manage_user(actor, target) -> bool:
    from .utils import is_hq

    if is_privileged_account(target):
        return is_security_admin(actor)
    return is_security_admin(actor) or is_hq(actor)
