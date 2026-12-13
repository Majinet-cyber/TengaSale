"""One rule for which contract number a person sees.

Connected mode: only the number Upya issued (A + 8 digits). Until Upya issues
it, show nothing and say it's pending — never a Tenga-made number.
Demo mode: the local demo number, labelled as demo by the caller.
"""

import re

UPYA_CONTRACT_RE = re.compile(r"^A\d{8}$")
UPYA_CLIENT_RE = re.compile(r"^C\d{9}$")
PENDING_LABEL = "Upya number pending"


def is_upya_contract_number(value) -> bool:
    return bool(UPYA_CONTRACT_RE.match(str(value or "")))


def is_upya_client_number(value) -> bool:
    return bool(UPYA_CLIENT_RE.match(str(value or "")))


def display_contract_number(application=None, local_number="") -> str:
    from core.operating_mode import is_demo

    upya = getattr(application, "upya_contract_number", "") if application is not None else ""
    if is_upya_contract_number(upya):
        return upya
    if is_upya_contract_number(local_number):
        return local_number
    return local_number if is_demo() else ""
