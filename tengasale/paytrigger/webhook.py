"""
PayTrigger's status callback (Partner API 3.5).

PayTrigger signs the body with the partner API key, by the same method as requests (1.2), in a
`sign` header. It repeats a callback until it hears {"code": 200}, so:
* a verified callback is answered 200 once it is stored, and a repeat is answered 200 again;
* a callback whose signature fails is stored as unverified, changes nothing, and is answered with
  PayTrigger's own signature error (40000), so a real one is resent.

Until a key is on the server, calls are only recorded (names, never values), as before, so the
portal's "Test callback URL" button still shows what arrives.
"""

import json
import logging

from django.http import JsonResponse

from .client import api_key
from .services import handle_callback
from .signing import verify

logger = logging.getLogger("tengasale.paytrigger")
MAX_BODY = 64 * 1024
DEVICE_FIELDS = ("imei", "deviceTag", "orderNum", "notifyType", "state", "serverState", "mobileStatus")


def handle(request, audit=None):
    if request.method != "POST":
        if audit:
            audit(False)
        return JsonResponse({"ok": True, "received": True, "provider": "paytrigger"})
    key = api_key()
    if not key:
        if audit:
            audit(False)
        return JsonResponse({"ok": True, "received": True, "provider": "paytrigger"})

    if len(request.body) > MAX_BODY:
        return JsonResponse({"code": 400, "message": "bad request", "ok": False}, status=400)
    try:
        body = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        body = None
    if not isinstance(body, dict):
        if audit:
            audit(False)
        return JsonResponse({"code": 400, "message": "bad request", "ok": False}, status=400)

    verified = verify(body, request.headers.get("sign", ""), key)
    if audit:
        audit(verified)
    try:
        callback, _ = handle_callback(body, verified)
    except Exception:
        logger.exception("paytrigger_callback_failed")
        return JsonResponse({"code": 500, "message": "Server Error", "ok": False}, status=500)
    if not verified and not any(body.get(k) for k in DEVICE_FIELDS):
        # PayTrigger's "Test callback URL" sends an unsigned {"msg": "hello"}. It names no phone,
        # so it can change nothing: answer 200 so the address passes the portal's test.
        return JsonResponse({"code": 200, "message": "Success", "ok": True})
    if not verified:
        logger.warning("paytrigger_callback_unverified id=%s", callback.pk)
        return JsonResponse({"code": 40000, "message": "Sign error", "ok": False}, status=401)
    return JsonResponse({"code": 200, "message": "Success", "ok": True})
