"""
PayTrigger request signing, as set out in section 1.2 of the Partner API document (18 May 2026).

1. Take the JSON body, drop null values, sort the remaining top-level names by ASCII order and
   join them as name=value&name=value. Nested lists are sent as JSON strings, so they are signed
   as that exact string.
2. HMAC-SHA256 the text with the API key, as an upper-case hex string.
3. Base64 the hex string. That is the `sign` header.

Booleans are written true/false (Java style), never Python's True/False (document Q&A 1).
The same function checks the `sign` header on callbacks PayTrigger sends to Tenga.
"""

import base64
import hashlib
import hmac
import json


def _text(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    return str(value)


def sign_content(body: dict) -> str:
    """The text that is signed: non-null fields sorted by name, as k=v joined with &."""
    return "&".join(f"{key}={_text(body[key])}" for key in sorted(body) if body[key] is not None)


def sign(body: dict, api_key: str) -> str:
    digest = hmac.new(api_key.encode("utf-8"), sign_content(body).encode("utf-8"), hashlib.sha256)
    return base64.b64encode(digest.hexdigest().upper().encode("ascii")).decode("ascii")


def verify(body: dict, signature: str, api_key: str) -> bool:
    if not (api_key and signature and isinstance(body, dict)):
        return False
    return hmac.compare_digest(sign(body, api_key), signature.strip())
