"""Release metadata endpoints. Read-only, same-origin, never cached."""
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from . import release


def _may_read_notes(user) -> bool:
    """Release notes are internal: HQ and Django staff only. Everyone else is
    told only that a new version exists."""
    if not getattr(user, "is_authenticated", False):
        return False
    if user.is_superuser or user.is_staff:
        return True
    from accounts.utils import get_user_portal_role

    return get_user_portal_role(user) == "hq"


def _payload_for(user) -> dict:
    payload = release.public_payload()
    if not _may_read_notes(user):
        payload = {**payload, "notes": [], "has_notes": False}
    return payload


@require_GET
@never_cache
def app_version(request):
    """The release the answering worker is serving: version, build, date, notes."""
    response = JsonResponse(_payload_for(request.user))
    response["Cache-Control"] = "no-store, max-age=0"
    response["X-Robots-Tag"] = "noindex"
    return response


@never_cache
def about(request):
    current = _payload_for(request.user)
    history = release.history() if _may_read_notes(request.user) else []
    seen = False
    if request.user.is_authenticated:
        try:
            from core.models import AppVersionSeen
            record = release.ensure_release_record()
            seen = AppVersionSeen.objects.filter(user=request.user, version=record).exists()
        except Exception:
            seen = False
    template = "core/about.html" if request.user.is_authenticated else "core/about_public.html"
    return render(request, template, {"release": current, "history": history, "notes_seen": seen})


@login_required
@require_POST
def release_notes_seen(request):
    """Reading notes is separate from installing an update: only records that the notes were read."""
    from core.models import AppVersionSeen
    record = release.ensure_release_record()
    AppVersionSeen.objects.get_or_create(user=request.user, version=record)
    return JsonResponse({"ok": True})
