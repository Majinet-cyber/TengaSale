# Tenga → Upya mapping sheet

Source of truth for the onboarding writer (`upya_sync/outbox.py`, `upya_sync/writer.py`).
Endpoints are from the v1 OpenAPI snapshot in `docs/upya-openapi-v1.yaml`. Anything marked
**unconfirmed** must be checked against our tenant before `UPYA_WRITES_ENABLED` is turned on.

Authority: Tenga owns the merchant interface, evidence, review, the human decision and the audit trail.
Upya owns PAYGo contract state, schedule, balance, payment allocation and device entitlement.

| Local field | Remote field | Required | Authority | Validation | Sent when | Reconciliation rule |
|---|---|---|---|---|---|---|
| `tenga:{application id}` (hidden) | `clients.externalId` | Yes (our lookup key) | Tenga | One client per externalId | After human approval | `POST /clients/search {"externalId": …}` before any create and after a timeout. Never match a customer by name or phone alone. |
| — | `clients.clientNumber` | Issued by Upya | **Upya** | `C` + 9 digits | Returned | Stored as `FinancingApplication.upya_client_number`; any other format → needs reconciliation. |
| `customer_name` (split on first space) | `profile.firstName` / `profile.lastName` | **Unconfirmed** for our tenant | Tenga | Non-empty | With the client | Upya value wins after creation. |
| `customer_phone` (9 digits) | `contact.mainMobile` as `+265…` | **Unconfirmed** | Tenga | +265 and 9 digits | With the client | Not used as a matching key. |
| — | `clients.status` = `Approved` | Optional | Tenga decision recorded as onboarding status only | Enum | With the client | This is not an Upya contract approval. |
| `tenga:{application id}` (hidden) | `contracts.externalId` | Yes (our key) | Tenga | One contract per externalId | After the client exists | `POST /contracts/search {"externalId": …}` before every create and after a timeout. Two or more matches go to HQ. |
| `DeviceDeal.upya_deal_number` | `contracts.dealNumber` | Yes | HQ mapping | Must be filled by HQ | With the contract | If it is blank the item is **held**. We never guess a deal. |
| Frozen quote version | `contracts.dealVersion` | **Unconfirmed** | Upya deal versioning | ≥ 1 | Not sent yet | Need Upya's answer on version alignment. |
| Bound IMEI 1 | `contracts.serialNumber` (only with `signed: true`) | Conditional | Tenga device match | 15 digits + Luhn, reserved | **Not sent yet** | Signing and asset binding wait for the tenant workflow. |
| Merchant / agent | `respAgent`, `recorder` | **Unconfirmed** | Upya agents | Must exist in Upya | Not sent yet | Agent mapping is needed from HQ. |
| `FinancingApplication.upya_contract_number` | `contracts.contractNumber` | Issued by Upya | **Upya** | `A` + 8 digits | Stored on success | This is the only contract number people see in connected mode. Until it exists, screens say "Upya number pending". Tenga-made TS/A-numbers are internal keys only. |
| Payment reference | Airtel → Upya allocation | — | Upya | — | Never written by Tenga | Existing Airtel-to-Upya route is unchanged. |
| KYC images, signatures, call recordings, notes, risk data | — | — | Tenga | — | **Never sent** | Needs a documented endpoint and policy first. |

## Not implemented on purpose

- `/contracts/{n}/approve`, signing, asset binding, `/assets/{serial}/sync`, payments and pay-off. Our tenant's order and permissions are unconfirmed, so these stay unavailable. HQ sees one explanation.
- Webhook-driven status updates for entitlement. Readiness currently reads the existing `UpyaAsset` read-sync, and the handover checklist waits on it.

## Operating

- `TENGA_OPERATING_MODE=connected` and `UPYA_WRITES_ENABLED=true` must both be set, and both need separate authorisation.
- `python manage.py upya_outbox --status` shows the queue without sending anything. `python manage.py upya_outbox` sends due items.
- Retries back off. After 8 attempts an item becomes `needs_reconcile` for HQ. Creates are never retried blindly.
