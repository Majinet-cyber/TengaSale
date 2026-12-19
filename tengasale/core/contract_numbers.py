"""One rule for which contract number a person sees.

Always prefer the number Upya issued (A + 8 digits).
Connected mode: only Upya numbers; until issued, the caller says "pending".
Local/demo mode: fall back to the existing local number so live records keep
showing what merchants and customers already know.
"""

import re

UPYA_CONTRACT_RE = re.compile(r"^A\d{8}$")
UPYA_CLIENT_RE = re.compile(r"^C\d{6,11}$")  # length follows the rule set in Upya
PENDING_LABEL = "Upya number pending"


def is_upya_contract_number(value) -> bool:
    return bool(UPYA_CONTRACT_RE.match(str(value or "")))


def is_upya_client_number(value) -> bool:
    return bool(UPYA_CLIENT_RE.match(str(value or "")))


def display_contract_number(application=None, local_number="") -> str:
    from core.operating_mode import is_connected

    upya = getattr(application, "upya_contract_number", "") if application is not None else ""
    if is_upya_contract_number(upya):
        return upya
    if is_upya_contract_number(local_number):
        return local_number
    return "" if is_connected() else local_number
