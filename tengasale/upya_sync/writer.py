"""Narrow, authenticated Upya writer: only the documented onboarding creates.

Creates are sent ONCE (no transport-level retry). A timeout raises
``UpyaUnavailable`` and the outbox looks the record up before trying again.
Refuses to run unless ``upya_writes_allowed()``.
"""

from __future__ import annotations

from core.operating_mode import upya_writes_allowed

from .client import UpyaError, UpyaManageClient, UpyaNotConfigured, UpyaUnavailable


class UpyaAmbiguous(UpyaError):
    """More than one remote record matches our reference: HQ must reconcile."""


class UpyaOnboardingWriter:
    def __init__(self, session=None):
        self._reader = UpyaManageClient(session=session, max_retries=2)
        self._once = UpyaManageClient(session=session, max_retries=0)

    @staticmethod
    def _guard():
        if not upya_writes_allowed():
            raise UpyaNotConfigured("Upya writes are disabled for this deployment.")

    def find_client_by_external_id(self, external_id: str) -> str:
        page = self._reader.search_page("clients", {"externalId": external_id}, per_page=2)
        if len(page.data) > 1:
            raise UpyaAmbiguous("More than one Upya client has this reference.")
        return str(page.data[0].get("clientNumber")) if page.data else ""

    def create_client(self, payload: dict) -> str:
        self._guard()
        raw = self._once._request("POST", "/clients", json=payload)
        data = raw.get("data", raw) if isinstance(raw, dict) else {}
        return str((data or {}).get("clientNumber") or "")

    def find_contract_by_external_id(self, external_id: str) -> str:
        page = self._reader.search_page("contracts", {"externalId": external_id}, per_page=2)
        if len(page.data) > 1:
            raise UpyaAmbiguous("More than one Upya contract has this reference.")
        return str(page.data[0].get("contractNumber")) if page.data else ""

    def create_contract(self, payload: dict) -> str:
        self._guard()
        raw = self._once._request("POST", "/contracts", json=payload)
        data = raw.get("data", raw) if isinstance(raw, dict) else {}
        return str((data or {}).get("contractNumber") or "")

