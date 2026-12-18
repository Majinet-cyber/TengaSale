"""Two-step sign-in with an authenticator app (TOTP, RFC 6238).

* Secrets are encrypted at rest with Fernet. Keys come from MFA_ENCRYPTION_KEYS
  (comma-separated, newest first, for rotation); without it a key is derived
  from SECRET_KEY. Rotating SECRET_KEY without MFA_ENCRYPTION_KEYS means every
  user must set up their authenticator again.
* A code is accepted at most once: the time step it belongs to must be newer
  than the last one used.
* Recovery codes are single use and stored only as keyed hashes.
* Nothing here logs a secret or a code.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time

from django.conf import settings
from django.db import transaction
from django.utils import timezone

ISSUER = "Tenga"
PERIOD = 30
RECOVERY_CODE_COUNT = 10
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I


# ── Encryption ───────────────────────────────────────────────────────────────

def _derived_key() -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    raw = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"tenga-mfa-v1", info=b"totp-secret").derive(
        settings.SECRET_KEY.encode("utf-8")
    )
    return base64.urlsafe_b64encode(raw)


def _usable_key(configured: str) -> bytes:
    """A configured key as Fernet needs it.

    A proper Fernet key (32 url-safe base64 bytes) is used as is. Anything else
    (a passphrase, a key with a missing "=", a hex string) is turned into one
    with HKDF instead of crashing the sign-in pages. Nothing can have been
    encrypted with an unusable value, so this changes no stored secret.
    """
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    try:
        Fernet(configured.encode())
        return configured.encode()
    except (ValueError, TypeError):
        import logging

        logging.getLogger("tengasale.mfa").warning(
            "MFA_ENCRYPTION_KEYS holds a value that is not a Fernet key; using a key derived from it.")
        raw = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"tenga-mfa-configured-v1", info=b"totp-secret").derive(
            configured.encode("utf-8"))
        return base64.urlsafe_b64encode(raw)


def _fernet():
    from cryptography.fernet import Fernet, MultiFernet

    configured = [k.strip() for k in (getattr(settings, "MFA_ENCRYPTION_KEYS", "") or "").split(",") if k.strip()]
    keys = [_usable_key(k) for k in configured] or [_derived_key()]
    if configured:
        keys.append(_derived_key())  # still read secrets written before a key was configured
    return MultiFernet([Fernet(k) for k in keys])


def encrypt_secret(secret: str) -> str:
    return _fernet().encrypt(secret.encode("ascii")).decode("ascii")


def decrypt_secret(token: str) -> str:
    return _fernet().decrypt(token.encode("ascii")).decode("ascii")


# ── Enrolment ────────────────────────────────────────────────────────────────

def has_mfa(user) -> bool:
    from .models import MFADevice

    return bool(getattr(user, "pk", None)) and MFADevice.objects.filter(user=user, confirmed_at__isnull=False).exists()


def start_enrolment(user):
    """A fresh unconfirmed secret; replaces any earlier unconfirmed one."""
    import pyotp

    from .models import MFADevice

    device = MFADevice.objects.filter(user=user).first()
    if device and device.is_confirmed:
        return device
    secret = pyotp.random_base32()
    if device:
        device.secret_encrypted = encrypt_secret(secret)
        device.last_used_step = 0
        device.save(update_fields=["secret_encrypted", "last_used_step"])
    else:
        device = MFADevice.objects.create(user=user, secret_encrypted=encrypt_secret(secret))
    return device


def provisioning_uri(device) -> str:
    import pyotp

    label = device.user.email or device.user.get_username()
    return pyotp.TOTP(decrypt_secret(device.secret_encrypted)).provisioning_uri(name=label, issuer_name=ISSUER)


def qr_svg(uri: str) -> str:
    import io

    import segno

    out = io.BytesIO()
    segno.make(uri, error="m").save(out, kind="svg", scale=5, border=2, xmldecl=False, svgns=True, omitsize=True, dark="#141414", light="#ffffff")
    return out.getvalue().decode("utf-8")


def manual_key(device) -> str:
    secret = decrypt_secret(device.secret_encrypted)
    return " ".join(secret[i:i + 4] for i in range(0, len(secret), 4))


def _normalise_code(code: str) -> str:
    return "".join(ch for ch in str(code or "") if ch.isdigit())


def verify_totp(device, code: str, *, now: float | None = None) -> bool:
    """True once per accepted time step (±1 step for clock drift)."""
    import pyotp

    from .models import MFADevice

    code = _normalise_code(code)
    if len(code) != 6:
        return False
    now = time.time() if now is None else now
    with transaction.atomic():
        locked = MFADevice.objects.select_for_update().get(pk=device.pk)
        totp = pyotp.TOTP(decrypt_secret(locked.secret_encrypted))
        for offset in (0, -1, 1):
            moment = now + offset * PERIOD
            step = int(moment // PERIOD)
            if step <= locked.last_used_step:
                continue
            if hmac.compare_digest(totp.at(moment), code):
                locked.last_used_step = step
                locked.last_used_at = timezone.now()
                locked.save(update_fields=["last_used_step", "last_used_at"])
                device.last_used_step = step
                return True
    return False


def confirm_enrolment(device, code: str) -> list[str] | None:
    """Confirm with a first code; returns the new recovery codes (shown once)."""
    if device.is_confirmed or not verify_totp(device, code):
        return None
    device.confirmed_at = timezone.now()
    device.save(update_fields=["confirmed_at"])
    return new_recovery_codes(device.user)


# ── Recovery codes ───────────────────────────────────────────────────────────

def _code_hash(code: str) -> str:
    normal = "".join(ch for ch in str(code or "").upper() if ch.isalnum())
    key = hashlib.sha256(("tenga-recovery|" + settings.SECRET_KEY).encode()).digest()
    return hmac.new(key, normal.encode(), hashlib.sha256).hexdigest()


def new_recovery_codes(user) -> list[str]:
    from .models import MFARecoveryCode

    codes = []
    for _ in range(RECOVERY_CODE_COUNT):
        raw = "".join(secrets.choice(_ALPHABET) for _ in range(8))
        codes.append(f"{raw[:4]}-{raw[4:]}")
    with transaction.atomic():
        MFARecoveryCode.objects.filter(user=user).delete()
        MFARecoveryCode.objects.bulk_create([MFARecoveryCode(user=user, code_hash=_code_hash(c)) for c in codes])
    return codes


def use_recovery_code(user, code: str) -> bool:
    from .models import MFARecoveryCode

    with transaction.atomic():
        row = (
            MFARecoveryCode.objects.select_for_update()
            .filter(user=user, code_hash=_code_hash(code), used_at__isnull=True)
            .first()
        )
        if not row:
            return False
        row.used_at = timezone.now()
        row.save(update_fields=["used_at"])
        return True


def recovery_codes_left(user) -> int:
    from .models import MFARecoveryCode

    return MFARecoveryCode.objects.filter(user=user, used_at__isnull=True).count()


def reset_mfa(user) -> None:
    from .models import MFADevice, MFARecoveryCode

    with transaction.atomic():
        MFADevice.objects.filter(user=user).delete()
        MFARecoveryCode.objects.filter(user=user).delete()


# ── Policy ───────────────────────────────────────────────────────────────────

def required_for(user) -> bool:
    """Two-step sign-in is required for superusers and the roles listed in
    MFA_REQUIRED_ROLES. Required means "set it up at next sign-in", never a
    lock-out: the person enrols with their own phone."""
    if not getattr(user, "is_authenticated", False):
        return False
    roles = {r.strip() for r in (getattr(settings, "MFA_REQUIRED_ROLES", "") or "").split(",") if r.strip()}
    if user.is_superuser and getattr(settings, "MFA_REQUIRED_FOR_SUPERUSERS", False):
        return True
    if not roles:
        return False
    from .forms import user_role_code

    return user_role_code(user) in roles


# ── Sessions ─────────────────────────────────────────────────────────────────

def revoke_sessions(user, *, keep_session_key: str | None = None) -> int:
    """End every signed-in session of this user (database session store)."""
    from django.contrib.sessions.models import Session

    revoked = 0
    uid = str(user.pk)
    for session in Session.objects.filter(expire_date__gt=timezone.now()).iterator():
        if keep_session_key and session.session_key == keep_session_key:
            continue
        try:
            data = session.get_decoded()
        except Exception:
            continue
        if str(data.get("_auth_user_id")) == uid:
            session.delete()
            revoked += 1
    return revoked


def active_sessions(user) -> list[dict]:
    from django.contrib.sessions.models import Session

    uid = str(user.pk)
    rows = []
    for session in Session.objects.filter(expire_date__gt=timezone.now()).iterator():
        try:
            data = session.get_decoded()
        except Exception:
            continue
        if str(data.get("_auth_user_id")) == uid:
            rows.append({"expires": session.expire_date, "signed_in_at": data.get("tenga_signed_in_at", "")})
    return rows


FRESH_AUTH_KEY = "tenga_fresh_auth_at"


def mark_fresh(request) -> None:
    request.session[FRESH_AUTH_KEY] = int(time.time())


def is_fresh(request, max_age: int | None = None) -> bool:
    max_age = max_age or getattr(settings, "FRESH_AUTH_SECONDS", 15 * 60)
    stamp = request.session.get(FRESH_AUTH_KEY) or 0
    return (time.time() - stamp) <= max_age
