"""What the HQ menu may show. The server check (HQRoleGuardMiddleware) is the control; this only hides dead links."""
from django.utils.functional import SimpleLazyObject

from . import roles
from .services import ALL_HQ_MODULES


class _Can(dict):
    def __missing__(self, key):
        return False


def _can(request):
    user = request.user
    if not user.is_authenticated:
        return _Can()
    if not roles.has_job_roles(user) or roles.s.is_ceo_or_super_admin(user):
        return _Can({m: True for m in ALL_HQ_MODULES})
    return _Can({m: True for m in roles.effective_modules(user, request)})


def _nav(request):
    from core.hq_nav import build

    return build(getattr(getattr(request, "resolver_match", None), "url_name", "") or "", _can(request))


def hq_access(request):
    return {
        "hq_nav": SimpleLazyObject(lambda: _nav(request)),
        "hq_can": SimpleLazyObject(lambda: _can(request)),
        "my_role_assignments": SimpleLazyObject(lambda: roles.active_assignments(request.user)),
        "active_role_assignment_id": request.session.get("active_role_assignment") if hasattr(request, "session") else None,
    }
