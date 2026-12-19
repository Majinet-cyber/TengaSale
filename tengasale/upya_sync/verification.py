"""Prove, with real read-only calls, what Tenga can read from Upya."""
from __future__ import annotations

from django.conf import settings

from .client import UpyaAuthError, UpyaError, UpyaManageClient, UpyaNotConfigured, manage_configured
from .models import UpyaConnectionCheck

REQUIRED = ("contracts", "assets", "payments")      # the sync cannot work without these
OPTIONAL = ("clients", "products", "deals", "agents", "schedules", "commissions")
LABELS = {
    "contracts": "Contracts", "assets": "Devices", "payments": "Payments", "clients": "Customers",
    "products": "Products", "deals": "Deals", "agents": "Agents", "schedules": "Schedules", "commissions": "Commissions",
}


COUNTABLE = {"contracts", "assets", "payments", "clients"}  # the rest have no /count endpoint in Upya's API


def _total(client, name: str) -> int:
    if name in COUNTABLE:
        return client.count(name)
    return client.search_page(name, per_page=1).total  # only the paging total is kept


def _code(exc: UpyaError) -> str:
    if isinstance(exc, UpyaNotConfigured):
        return "NOT_CONFIGURED"
    return exc.code or ("UNREACHABLE" if exc.status is None else f"HTTP_{exc.status}")


def setup_hints() -> list[str]:
    """Likely mistakes in the saved login. Describes its shape only, never its value."""
    if not manage_configured():
        return ["The Upya username or password is missing from the server settings."]
    username, password = str(settings.UPYA_MANAGE_USERNAME), str(settings.UPYA_MANAGE_PASSWORD)
    hints = []
    if username.strip() == password.strip():
        hints.append("The saved username and password are the same. Use the username and password from manage.upya.io.")
    for name, value in (("username", username), ("password", password)):
        if value != value.strip():
            hints.append(f"The saved {name} starts or ends with a space or line break.")
        if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
            hints.append(f"The saved {name} is wrapped in quotation marks, which are sent as part of it.")
    return hints


def run_check(*, trigger: str = "command", user=None, client: UpyaManageClient | None = None) -> UpyaConnectionCheck:
    client = client or UpyaManageClient(max_retries=1)
    results: dict[str, dict] = {}
    stop = None
    for name in REQUIRED + OPTIONAL:
        if stop:  # refused sign-in or no connection: asking again cannot help, and repeated refusals may lock the account
            results[name] = {"ok": False, "code": stop, "message": "Not asked: the first request already failed."}
            continue
        try:
            results[name] = {"ok": True, "count": _total(client, name)}
        except UpyaError as exc:
            code = _code(exc)
            results[name] = {"ok": False, "code": code, "message": str(exc), "request_id": exc.request_id}
            refused_sign_in = isinstance(exc, UpyaAuthError) and exc.status == 401
            if refused_sign_in or code in ("NOT_CONFIGURED", "UNREACHABLE"):
                stop = code
    results["setup"] = {"hints": setup_hints()}
    return UpyaConnectionCheck.objects.create(
        trigger=trigger, checked_by=user, results=results, ok=all(results[n]["ok"] for n in REQUIRED))


def latest_check() -> UpyaConnectionCheck | None:
    return UpyaConnectionCheck.objects.first()


def rows(check: UpyaConnectionCheck | None) -> list[dict]:
    if check is None:
        return []
    return [{"key": k, "label": LABELS[k], "required": k in REQUIRED, **check.results[k]}
            for k in REQUIRED + OPTIONAL if k in check.results]


def diagnosis(check: UpyaConnectionCheck | None, fresh: dict) -> dict:
    """One honest sentence about the connection. "ok" needs a successful check and a current copy."""
    if not manage_configured():
        return {"level": "bad", "title": "Upya is not set up",
                "text": "Add the Upya username and password to the server settings, then test the connection."}
    if check is None:
        return {"level": "warn", "title": "Connection not tested",
                "text": "A login is saved, but Tenga has not asked Upya anything with it yet."}
    codes = {row["code"] for row in rows(check) if not row["ok"] and row["required"]}
    if "AUTHENTICATION" in codes:
        return {"level": "bad", "title": "Upya refuses Tenga's login",
                "text": "Either the username or password is wrong, or Upya has not switched on API access for this account. "
                        "Upya gives the same answer for both. Nothing is being copied."}
    if "UNREACHABLE" in codes:
        return {"level": "bad", "title": "Upya did not answer",
                "text": "Tenga could not reach Upya at the last test. Try again in a few minutes."}
    if codes:
        refused = ", ".join(r["label"].lower() for r in rows(check) if not r["ok"] and r["required"])
        return {"level": "warn", "title": "Connected, but some records are closed to Tenga",
                "text": f"Upya accepts the login but refused: {refused}."}
    if not fresh["has_data"]:
        return {"level": "warn", "title": "Connection verified, nothing copied yet",
                "text": "Upya answered every required question. Copy the records to start."}
    if fresh["last_failed"] or fresh["is_stale"]:
        return {"level": "warn", "title": "Connected, but the copy is out of date",
                "text": "The last refresh did not finish or is more than three hours old."}
    return {"level": "ok", "title": "Connected and up to date", "text": "Upya's records are copied and current."}
