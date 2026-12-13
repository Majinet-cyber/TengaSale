"""Recognise a phone by IMEI, then decide whether it may be bound to a deal.

One service backs both the optional pre-approval "Scan phone" shortcut and
the mandatory post-approval match. Rules:

* Only deliberate separator cleanup (spaces, hyphens, dots, slashes). Letters
  or other characters mean "not an IMEI" — never silently stripped.
* 15 ASCII digits and a valid Luhn check digit, checked on the server.
* Tenga's own verified stock (exact IMEI) is consulted first. It is the only
  source allowed to state a specific memory variant.
* Unfamiliar units go to a provider behind ``DeviceInfoProvider``. In demo
  mode and tests that is a synthetic test double; the paid provider is used
  only when ``core.operating_mode.imei_provider_allowed()``.
* We never guess RAM, storage, colour, warranty, ownership, blacklist or lock
  compatibility. A family-name match is not a variant match.
* Identifiers are redacted everywhere except the approved server-to-provider
  request.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Iterable, Optional

logger = logging.getLogger(__name__)

# ── Status vocabulary (stable; templates and JSON use these) ─────────────────
INVALID = "invalid"
MATCHED = "matched"              # model and variant confirmed
CONFIRM_VARIANT = "confirm_variant"  # model matched; memory must be confirmed
MISMATCH = "mismatch"
UNKNOWN = "unknown"              # no source recognised the TAC/IMEI
UNAVAILABLE = "unavailable"      # provider offline / rate limited / not configured
DUPLICATE = "duplicate"

MESSAGES = {
    INVALID: "That isn't a valid IMEI. Check the 15 digits shown by *#06#.",
    CONFIRM_VARIANT: "Model matched · Confirm storage",
    MATCHED: "Model and storage matched",
    MISMATCH: "This phone doesn't match the approved deal.",
    UNKNOWN: "We couldn't confirm this model.",
    UNAVAILABLE: "We couldn't confirm this model right now. Try again shortly.",
    DUPLICATE: "This phone is already linked to another active Tenga case. Contact support.",
}

_SEPARATORS = re.compile(r"[\s\-./]")
_SIGNIFICANT_TOKENS = ("pro", "plus", "max", "ultra", "lite", "mini", "neo", "prime", "5g", "4g", "fe")
_BRAND_ALIASES = {
    "tecnomobile": "tecno",
    "tecno": "tecno",
    "samsung": "samsung",
    "samsungelectronics": "samsung",
    "itel": "itel",
    "itelmobile": "itel",
    "infinix": "infinix",
    "infinixmobile": "infinix",
}


# ── IMEI syntax ─────────────────────────────────────────────────────────────
def luhn_ok(digits: str) -> bool:
    if not digits.isascii() or not digits.isdigit():
        return False
    total = 0
    for idx, ch in enumerate(reversed(digits)):
        n = ord(ch) - 48
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def clean_imei(value) -> Optional[str]:
    """Return the 15-digit IMEI or None. Keeps leading zeros."""
    raw = str(value or "").strip()
    if not raw:
        return None
    compact = _SEPARATORS.sub("", raw)
    if len(compact) != 15 or not compact.isascii() or not compact.isdigit():
        return None
    return compact if luhn_ok(compact) else None


def luhn_fix(value) -> str:
    """For 15 digits that fail only the check digit, return the corrected IMEI.

    Lets the screen say "so close — did you mean …5?" instead of a bare error.
    Never auto-applied on the server: the merchant must choose it.
    """
    compact = _SEPARATORS.sub("", str(value or "").strip())
    if len(compact) != 15 or not compact.isascii() or not compact.isdigit() or luhn_ok(compact):
        return ""
    for d in "0123456789":
        if luhn_ok(compact[:14] + d):
            return compact[:14] + d
    return ""


def tac_of(imei: str) -> str:
    return imei[:8]


def redact(imei: str) -> str:
    """Safe for logs, URLs, analytics and UI: TAC prefix hidden, last 4 kept."""
    s = str(imei or "")
    return f"••••{s[-4:]}" if len(s) >= 4 else "••••"


_LABELLED = re.compile(r"IMEI\s*(?:#|no\.?|number)?\s*([12])?\s*[:=]?\s*([0-9][0-9 \-./]{13,22}[0-9])", re.I)


def extract_box_imeis(text: str) -> dict:
    """Pick IMEI 1 / IMEI 2 out of scanned box-label text.

    Returns ``{"imei1": str|None, "imei2": str|None, "rejected": [reason,...]}``.
    Serial numbers and merged barcodes are rejected rather than guessed.
    """
    out = {"imei1": None, "imei2": None, "rejected": []}
    found: list[tuple[Optional[str], str]] = []
    for m in _LABELLED.finditer(text or ""):
        slot, candidate = m.group(1), m.group(2)
        imei = clean_imei(candidate)
        if imei:
            found.append((slot, imei))
        else:
            compact = _SEPARATORS.sub("", candidate)
            out["rejected"].append("merged_or_invalid" if len(compact) > 15 else "invalid_checksum_or_length")
    if not found:
        # Unlabelled: accept only a stand-alone Luhn-valid 15-digit token.
        for token in re.findall(r"(?<!\d)\d{15}(?!\d)", text or ""):
            if luhn_ok(token):
                found.append((None, token))
        for token in re.findall(r"(?<!\d)\d{16,}(?!\d)", text or ""):
            out["rejected"].append("merged_or_invalid")
    seen = []
    for slot, imei in found:
        if imei in seen:
            continue
        seen.append(imei)
        if slot == "1" and not out["imei1"]:
            out["imei1"] = imei
        elif slot == "2" and not out["imei2"]:
            out["imei2"] = imei
    for imei in seen:
        if imei in (out["imei1"], out["imei2"]):
            continue
        if not out["imei1"]:
            out["imei1"] = imei
        elif not out["imei2"]:
            out["imei2"] = imei
    return out


# ── Device identity ─────────────────────────────────────────────────────────
@dataclass(frozen=True)
class DeviceIdentity:
    brand: str
    model: str
    ram_gb: Optional[int] = None
    storage_gb: Optional[int] = None
    model_code: str = ""
    source: str = ""             # "stock" | "provider" | "test_double"
    variant_authoritative: bool = False  # only verified stock may set True

    @property
    def label(self) -> str:
        base = f"{self.brand} {self.model}".strip()
        if self.ram_gb and self.storage_gb:
            return f"{base} · {self.ram_gb} GB / {self.storage_gb} GB"
        return base


@dataclass
class Recognition:
    status: str
    imei1: str = ""
    imei2: str = ""
    identity: Optional[DeviceIdentity] = None
    expected: Optional[dict] = None
    variant_choices: list = field(default_factory=list)
    message: str = ""

    def to_public_dict(self) -> dict:
        """Safe JSON for the browser: no full identifiers, no provider text."""
        return {
            "status": self.status,
            "message": self.message or MESSAGES.get(self.status, ""),
            "imei1": redact(self.imei1) if self.imei1 else "",
            "imei2": redact(self.imei2) if self.imei2 else "",
            "device": self.identity.label if self.identity else "",
            "source": self.identity.source if self.identity else "",
            "attribution": "Source: imeicheck.com" if self.identity and self.identity.source == "imeicheck" else "",
            "expected": (self.expected or {}).get("label", ""),
            "variant_choices": self.variant_choices,
        }


# ── Providers ────────────────────────────────────────────────────────────────
class ProviderUnavailable(Exception):
    """Timeout, rate limit, missing key or any provider failure (message is safe)."""


class DeviceInfoProvider:
    name = "base"

    def lookup(self, imei: str) -> Optional[DeviceIdentity]:  # pragma: no cover - interface
        raise NotImplementedError


class StockProvider(DeviceInfoProvider):
    """Tenga's own verified stock, by exact IMEI in either slot."""

    name = "stock"

    def lookup(self, imei):
        from financing.models import Device

        from django.db.models import Q

        device = Device.objects.filter(Q(imei_1=imei) | Q(imei_2=imei)).first()
        if not device:
            return None
        ram, rom = _ram_rom_from_text(device.model)
        return DeviceIdentity(
            brand=device.brand,
            model=_strip_memory(device.model),
            ram_gb=ram,
            storage_gb=rom,
            source="stock",
            variant_authoritative=bool(ram and rom),
        )


class TestDoubleProvider(DeviceInfoProvider):
    """Synthetic TAC → model table. Never real TAC mappings; demo/tests only."""

    name = "test_double"

    # Synthetic TACs in the 99xxxxxx range (reserved-looking, not real allocations).
    TABLE = {
        "99000101": ("Samsung", "Galaxy A17", "SM-A175F"),
        "99000201": ("TECNO", "POP 20", "BG6"),
        "99000301": ("TECNO", "Spark 50", "KM5"),
        "99000401": ("itel", "A80", "A671L"),
        "99000501": ("Infinix", "Smart 10", "X6725"),
    }
    TIMEOUT_TAC = "99000901"
    RATE_LIMIT_TAC = "99000902"

    def lookup(self, imei):
        tac = tac_of(imei)
        if tac == self.TIMEOUT_TAC:
            raise ProviderUnavailable("timeout")
        if tac == self.RATE_LIMIT_TAC:
            raise ProviderUnavailable("rate_limited")
        row = self.TABLE.get(tac)
        if not row:
            return None
        brand, model, code = row
        # A TAC never reliably states memory, so leave the variant open.
        return DeviceIdentity(brand=brand, model=model, model_code=code, source="test_double")


class ImeiCheckProvider(DeviceInfoProvider):
    """Paid IMEICheck service. Parses structured brand/model only."""

    name = "provider"

    def lookup(self, imei):
        from core.operating_mode import imei_provider_allowed

        if not imei_provider_allowed():
            raise ProviderUnavailable("not_configured")
        from applications.services.imei_client import ImeiCheckClient

        raw = ImeiCheckClient().check_imei(imei)
        status = str(raw.get("status") or "").lower()
        if status not in ("success", "succes"):  # provider documents "succes"
            raise ProviderUnavailable("provider_error")
        obj = raw.get("object") or {}
        if not isinstance(obj, dict):
            raise ProviderUnavailable("unstructured")
        brand = _plain(obj.get("brand") or obj.get("manufacturer"))
        model = _plain(obj.get("model") or obj.get("name"))
        if not (brand and model):
            return None
        return DeviceIdentity(brand=brand, model=model, model_code=_plain(obj.get("modelCode") or ""), source="provider")


class ImeiCheckModelLookupProvider(DeviceInfoProvider):
    """IMEICheck "model / brand / name" lookup (documented free-with-key endpoint).

    Contract (imeicheck.com/imei-tac-database-info): GET with ``key``, a full
    Luhn-valid ``imei`` and ``format=json``; success only when ``status`` is
    exactly "succes"; structured ``object.brand/model/name``; 30 req/min,
    HTTP 429 with Retry-After. Server-side only, separate approved key, no
    shared cache: the result is kept only on the application it was asked for.
    """

    name = "imeicheck"
    DEFAULT_URL = "https://alpha.imeicheck.com/api/free_with_key/modelBrandName"

    def lookup(self, imei):
        from core.operating_mode import imei_model_lookup_allowed

        if not imei_model_lookup_allowed():
            raise ProviderUnavailable("not_configured")
        import requests
        from django.conf import settings

        url = getattr(settings, "IMEI_MODEL_LOOKUP_URL", "") or self.DEFAULT_URL
        try:
            resp = requests.get(
                url,
                params={"key": settings.IMEI_MODEL_LOOKUP_KEY, "imei": imei, "format": "json"},
                timeout=int(getattr(settings, "IMEI_CHECK_TIMEOUT_SECONDS", 20)),
                headers={"Accept": "application/json", "User-Agent": "Tenga/1.3"},
            )
        except requests.RequestException:
            raise ProviderUnavailable("timeout")
        if resp.status_code == 429:
            raise ProviderUnavailable("rate_limited")
        if resp.status_code != 200:
            raise ProviderUnavailable(f"http_{resp.status_code}")
        try:
            data = resp.json()
        except ValueError:
            raise ProviderUnavailable("unstructured")
        if not isinstance(data, dict) or data.get("status") != "succes":
            return None  # documented: anything else is not a successful identification
        obj = data.get("object") or {}
        if not isinstance(obj, dict):
            return None
        brand = _plain(obj.get("brand"))
        code = _plain(obj.get("model"))
        marketing = _plain(obj.get("name"))
        if not brand or not (marketing or code):
            return None
        # Prefer the marketing name for matching; keep the model code separately.
        return DeviceIdentity(brand=brand, model=marketing or code, model_code=code, source="imeicheck")


def default_providers() -> list[DeviceInfoProvider]:
    from core.operating_mode import imei_model_lookup_allowed, imei_provider_allowed, is_demo

    providers: list[DeviceInfoProvider] = [StockProvider()]
    if is_demo():
        providers.append(TestDoubleProvider())
        return providers
    if imei_model_lookup_allowed():
        providers.append(ImeiCheckModelLookupProvider())
    if imei_provider_allowed():
        providers.append(ImeiCheckProvider())
    return providers


# ── Name / variant matching ──────────────────────────────────────────────────
def _plain(value) -> str:
    text = re.sub(r"<[^>]*>", " ", str(value or ""))
    return re.sub(r"\s+", " ", text).strip()[:120]


def _ram_rom_from_text(text: str):
    """Parse "4+128", "4GB / 128GB", "4GB RAM / 128GB storage", "8GB 128GB", "128GB"."""
    t = str(text or "").lower()
    m = re.search(r"(\d+)\s*(?:gb)?\s*(?:ram)?\s*[+/]\s*(\d+)\s*(?:gb)?", t)
    if m:
        return int(m.group(1)), int(m.group(2))
    nums = [int(n) for n in re.findall(r"(\d+)\s*gb", t)]
    if len(nums) >= 2:
        return nums[0], nums[1]
    if len(nums) == 1 and nums[0] >= 16:
        return None, nums[0]
    return None, None


def _strip_memory(text: str) -> str:
    t = re.sub(r"\(?\s*\d+\s*(?:gb)?\s*[+/]\s*\d+\s*(?:gb)?\s*\)?", " ", str(text or ""), flags=re.I)
    t = re.sub(r"\b\d+\s*gb\b", " ", t, flags=re.I)
    return re.sub(r"\s+", " ", t).strip()


def canonical_brand(brand: str) -> str:
    key = re.sub(r"[^a-z0-9]", "", str(brand or "").lower())
    return _BRAND_ALIASES.get(key, key)


def model_key(brand: str, model: str) -> tuple[str, tuple[str, ...]]:
    """Return (canonical family string, significant tokens).

    "Galaxy" is decorative for Samsung; Pro / Plus / 4G / 5G etc. are kept as
    distinct tokens so "POP 20" never equals "POP 20 Pro".
    """
    b = canonical_brand(brand)
    m = _strip_memory(model).lower()
    m = re.sub(r"\([^)]*\)", " ", m)
    if b == "samsung":
        m = re.sub(r"\bgalaxy\b", " ", m)
    if b and m.replace(" ", "").startswith(b):
        m = m.replace(b, " ", 1)
    words = re.findall(r"[a-z0-9]+", m)
    tokens = tuple(sorted(w for w in words if w in _SIGNIFICANT_TOKENS))
    family = "".join(w for w in words if w not in _SIGNIFICANT_TOKENS)
    return f"{b}:{family}", tokens


def mismatch_message(actual_label: str, expected: dict) -> str:
    want = expected.get("label") or f"{expected.get('brand', '')} {expected.get('model', '')}".strip()
    def art(label):
        return "an" if label[:1].lower() in "aeiou" else "a"
    return f"This is {art(actual_label)} {actual_label}, not {art(want)} {want}. You can't continue this sale with this phone."


def expected_from_deal(deal) -> dict:
    brand = getattr(getattr(deal, "brand", None), "name", "") or ""
    model = getattr(deal, "model_name", "") or ""
    ram, rom = _ram_rom_from_text(getattr(deal, "specs", "") or "")
    label = f"{brand} {model}".strip()
    if ram and rom:
        label = f"{label} · {ram} GB / {rom} GB"
    return {"brand": brand, "model": model, "ram_gb": ram, "storage_gb": rom, "label": label}


def variant_choices_for(deal) -> list[dict]:
    """Active HQ catalogue variants of the same model family as ``deal``."""
    from deals.models import DeviceDeal

    if deal is None:
        return []
    want = model_key(getattr(deal.brand, "name", ""), deal.model_name)
    rows = []
    for d in DeviceDeal.objects.filter(is_active=True, brand=deal.brand).only("id", "model_name", "specs", "brand"):
        if model_key(d.brand.name, d.model_name) != want:
            continue
        ram, rom = _ram_rom_from_text(d.specs)
        if ram and rom and (ram, rom) not in [(r["ram_gb"], r["storage_gb"]) for r in rows]:
            rows.append({"deal_id": d.id, "ram_gb": ram, "storage_gb": rom, "label": f"{ram} GB / {rom} GB"})
    return sorted(rows, key=lambda r: (r["storage_gb"], r["ram_gb"]))


# ── Duplicate financing ──────────────────────────────────────────────────────
OPEN_APPLICATION_EXCLUDE = ("draft", "started", "rejected", "cancelled", "completed", "contract_complete")


def find_identifier_conflict(identifiers: Iterable[str], *, exclude_application_id=None) -> Optional[str]:
    """Return a non-sensitive conflict kind if any identifier is already in use.

    Checks both IMEI slots in either position across Tenga applications,
    active contracts and deployed Upya assets.
    """
    from django.db.models import Q

    ids = [i for i in identifiers if i]
    if not ids:
        return None
    from applications.models import FinancingApplication
    from applications.services.imei_validation import ACTIVE_CONTRACT_STATUSES
    from contracts.models import Contract

    app_qs = FinancingApplication.objects.filter(Q(imei_number__in=ids) | Q(imei_number_2__in=ids)).exclude(
        status__in=OPEN_APPLICATION_EXCLUDE
    )
    if exclude_application_id:
        app_qs = app_qs.exclude(pk=exclude_application_id)
    if app_qs.exists():
        return "application"
    c_qs = Contract.objects.filter(imei_number__in=ids, status__in=ACTIVE_CONTRACT_STATUSES)
    if exclude_application_id:
        c_qs = c_qs.exclude(application_id=exclude_application_id)
    if c_qs.exists():
        return "contract"
    try:
        from upya_sync.models import UpyaAsset

        if UpyaAsset.objects.filter(Q(serial_number__in=ids) | Q(imei2__in=ids), status__iexact="DEPLOYED").exists():
            return "upya_asset"
    except Exception:  # pragma: no cover - app missing in some setups
        logger.warning("Upya asset duplicate check unavailable")
    return None


# ── Orchestration ───────────────────────────────────────────────────────────
def identify(imei: str, providers: Optional[list[DeviceInfoProvider]] = None) -> tuple[Optional[DeviceIdentity], Optional[str]]:
    """Return (identity, failure_status). failure_status is UNKNOWN/UNAVAILABLE/None."""
    unavailable = False
    for provider in providers if providers is not None else default_providers():
        try:
            identity = provider.lookup(imei)
        except ProviderUnavailable as exc:
            logger.info("Device lookup unavailable via %s (%s) for %s", provider.name, exc, redact(imei))
            unavailable = True
            continue
        except Exception:
            logger.warning("Device lookup failed via %s for %s", provider.name, redact(imei))
            unavailable = True
            continue
        if identity:
            return identity, None
    return None, (UNAVAILABLE if unavailable else UNKNOWN)


def recognise(
    imei1,
    imei2="",
    *,
    deal=None,
    confirmed_storage_gb: Optional[int] = None,
    confirmed_ram_gb: Optional[int] = None,
    exclude_application_id=None,
    providers: Optional[list[DeviceInfoProvider]] = None,
    check_duplicates: bool = True,
) -> Recognition:
    """Validate, de-duplicate, identify and (if a deal is given) match."""
    i1 = clean_imei(imei1)
    i2 = clean_imei(imei2) if str(imei2 or "").strip() else ""
    if not i1 or (str(imei2 or "").strip() and not i2) or (i2 and i2 == i1):
        return Recognition(status=INVALID, message=MESSAGES[INVALID])

    if check_duplicates and find_identifier_conflict([i1, i2], exclude_application_id=exclude_application_id):
        return Recognition(status=DUPLICATE, imei1=i1, imei2=i2, message=MESSAGES[DUPLICATE])

    identity, failure = identify(i1, providers)
    if identity is None and i2:
        identity2, failure2 = identify(i2, providers)
        if identity2 is not None:
            identity, failure = identity2, None
        elif failure2 == UNAVAILABLE:
            failure = UNAVAILABLE
    if identity is None:
        return Recognition(status=failure or UNKNOWN, imei1=i1, imei2=i2, message=MESSAGES[failure or UNKNOWN])

    if deal is None:
        return Recognition(status=MATCHED if identity.variant_authoritative else CONFIRM_VARIANT,
                           imei1=i1, imei2=i2, identity=identity,
                           message=identity.label)

    expected = expected_from_deal(deal)
    if model_key(identity.brand, identity.model) != model_key(expected["brand"], expected["model"]):
        return Recognition(status=MISMATCH, imei1=i1, imei2=i2, identity=identity, expected=expected,
                           message=mismatch_message(identity.label, expected))

    # Same model family. Now the memory variant.
    if identity.variant_authoritative:
        have = (identity.ram_gb, identity.storage_gb)
    elif confirmed_storage_gb:
        have = (confirmed_ram_gb or expected["ram_gb"], int(confirmed_storage_gb))
    else:
        return Recognition(status=CONFIRM_VARIANT, imei1=i1, imei2=i2, identity=identity, expected=expected,
                           variant_choices=variant_choices_for(deal), message=MESSAGES[CONFIRM_VARIANT])

    want = (expected["ram_gb"], expected["storage_gb"])
    if want[1] is None:
        # The deal itself has no stated variant; we cannot confirm one.
        return Recognition(status=UNKNOWN, imei1=i1, imei2=i2, identity=identity, expected=expected,
                           message="This deal has no storage size on record. Ask HQ to update the deal.")
    if have[1] != want[1] or (want[0] and have[0] and have[0] != want[0]):
        shown = DeviceIdentity(identity.brand, identity.model, have[0], have[1], identity.model_code, identity.source)
        return Recognition(status=MISMATCH, imei1=i1, imei2=i2, identity=shown, expected=expected,
                           message=mismatch_message(shown.label, expected))
    shown = DeviceIdentity(identity.brand, identity.model, want[0], want[1], identity.model_code, identity.source,
                           identity.variant_authoritative)
    return Recognition(status=MATCHED, imei1=i1, imei2=i2, identity=shown, expected=expected,
                       message=MESSAGES[MATCHED])


# ── Final binding (server-authoritative, race-safe) ─────────────────────────
BINDABLE_STATUSES = {"approved", "approved_pending_device_lock", "imei_required", "device_locked"}


class BindingRefused(Exception):
    def __init__(self, status, message=""):
        super().__init__(status)
        self.status = status
        self.message = message or MESSAGES.get(status, "")


MERCHANT_CONFIRMED_REASON = "Merchant confirmed model and storage (lookup unavailable) · HQ review"


def bind_device(app, *, imei1, imei2="", seen_deal_id=None, confirmed_storage_gb=None, providers=None,
                allowed_statuses=None, merchant_confirmed=False):
    """Re-validate everything and reserve the identifiers for ``app``.

    Ignores whatever the browser believed (AJAX state): recognition, deal
    match, duplicates and the approved SKU are all checked again here.
    Returns the matched ``Recognition``. Raises ``BindingRefused``.
    """
    from django.db import IntegrityError, transaction
    from django.utils import timezone

    from applications.models import DeviceIdentifierReservation, FinancingApplication

    # Network lookup happens OUTSIDE the transaction / row locks.
    rec = recognise(imei1, imei2, deal=app.deal, confirmed_storage_gb=confirmed_storage_gb,
                    exclude_application_id=app.pk, providers=providers)
    manual = False
    if rec.status in (UNKNOWN, UNAVAILABLE) and merchant_confirmed:
        # No source could identify the phone. The merchant checked Settings and
        # confirms it is the approved model and storage. Allowed, but flagged for
        # HQ review. A phone positively identified as different is never allowed.
        expected = expected_from_deal(app.deal)
        if not confirmed_storage_gb or not expected["storage_gb"] or int(confirmed_storage_gb) != expected["storage_gb"]:
            raise BindingRefused(CONFIRM_VARIANT, "Choose the storage shown in Settings › About phone.")
        rec = Recognition(status=MATCHED, imei1=rec.imei1, imei2=rec.imei2, expected=expected,
                          identity=DeviceIdentity(expected["brand"], expected["model"], expected["ram_gb"],
                                                  expected["storage_gb"], source="merchant_confirmed"),
                          message="Confirmed by merchant")
        manual = True
    if rec.status != MATCHED:
        raise BindingRefused(rec.status, rec.message)

    try:
        with transaction.atomic():
            locked = FinancingApplication.objects.select_for_update().get(pk=app.pk)
            if locked.status not in (allowed_statuses or BINDABLE_STATUSES):
                raise BindingRefused("stale", "This case changed. Reload to see its current step.")
            if seen_deal_id is not None and str(locked.deal_id) != str(seen_deal_id):
                raise BindingRefused("stale", "The approved deal changed. Reload before continuing.")
            ids = [i for i in (rec.imei1, rec.imei2) if i]
            if find_identifier_conflict(ids, exclude_application_id=locked.pk):
                raise BindingRefused(DUPLICATE)
            now = timezone.now()
            # Release reservations whose owning case is closed (approved closure rule).
            DeviceIdentifierReservation.objects.filter(
                identifier__in=ids, released_at__isnull=True,
                application__status__in=("rejected", "cancelled"),
            ).update(released_at=now, release_reason="owner_closed")
            # Replacing this case's own unit before handover releases the old one.
            DeviceIdentifierReservation.objects.filter(
                application=locked, released_at__isnull=True,
            ).exclude(identifier__in=ids).update(released_at=now, release_reason="replaced_before_handover")
            held = set(DeviceIdentifierReservation.objects.filter(
                application=locked, released_at__isnull=True,
            ).values_list("identifier", flat=True))
            for slot, ident in enumerate(ids, start=1):
                if ident not in held:
                    DeviceIdentifierReservation.objects.create(identifier=ident, application=locked, slot=slot)
            locked.imei_number = rec.imei1
            locked.imei_number_2 = rec.imei2 or ""
            locked.imei_verified = not manual
            locked.imei_verification_status = (
                FinancingApplication.IMEI_STATUS_POSSIBLE if manual else FinancingApplication.IMEI_STATUS_MATCHED
            )
            locked.imei_api_brand = rec.identity.brand
            locked.imei_api_model = rec.identity.label
            locked.imei_verification_reason = MERCHANT_CONFIRMED_REASON if manual else f"Matched via {rec.identity.source}"
            locked.save(update_fields=[
                "imei_number", "imei_number_2", "imei_verified", "imei_verification_status",
                "imei_api_brand", "imei_api_model", "imei_verification_reason",
            ])
    except IntegrityError:
        raise BindingRefused(DUPLICATE)
    app.refresh_from_db()
    return rec
