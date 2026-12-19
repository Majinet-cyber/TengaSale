# Upya integration

## Authority boundary

> TENGA OWNS THE EXPERIENCE. UPYA OWNS PAYGO TRUTH.

For financed PAYGo contracts, Upya is authoritative for balances, payments, schedules, contract state and device entitlement. Tenga may retain local projections and operational records, but customer-facing finance reads must not derive authoritative values from them or silently fall back to them.

Cash sales are outside this rule.

## API surfaces

- Manage API: `UPYA_MANAGE_BASE_URL` (default `https://data.upya.io`), with separate Manage credentials.
- Payment Gateway: `UPYA_PAYMENT_GATEWAY_BASE_URL` (default `https://mm.api.upya.io`), with separate Payment Gateway credentials and client identifier.

Implemented Payment Gateway reads:

- `POST /api/payment/options/{clientIdentifier}`
- `GET /api/customer/details`
- `GET /api/customer/lastPayment`
- `POST /api/payment/checkStatus` (generic documented payload only)

Payment validation and confirmation are intentionally not called. The current provider-to-Upya allocation behavior must be confirmed first to prevent duplicate reconciliation.

## Configuration

```text
UPYA_ENABLED=false
UPYA_MANAGE_BASE_URL=https://data.upya.io
UPYA_MANAGE_USERNAME=
UPYA_MANAGE_PASSWORD=
UPYA_PAYMENT_GATEWAY_BASE_URL=https://mm.api.upya.io
UPYA_PAYMENT_GATEWAY_USERNAME=
UPYA_PAYMENT_GATEWAY_PASSWORD=
UPYA_PAYMENT_GATEWAY_CLIENT_IDENTIFIER=
UPYA_WEBHOOK_API_KEY=
UPYA_WEBHOOK_API_KEY_HEADER=api-key
UPYA_CONNECT_TIMEOUT=5
UPYA_READ_TIMEOUT=10
```

Never expose credentials to browser JavaScript or logs. Run `python manage.py upya_check` for configuration status, or add `--reference` for a read-only live lookup.

## Current audit map

| Current component | Current authority | Required authority | Change |
|---|---|---|---|
| Legacy `/api/ussd/` balance | Local `PaymentContract` arithmetic | Upya Payment Gateway | Replaced with fresh Upya payment options; no fallback |
| Legacy USSD payment intent | Local pending record only | Proven provider initiation linked to Upya | Disabled fail-closed pending reference confirmation |
| Airtel callback posting | Local repayment ledger/device-day mutation | Upya for financed PAYGo | Production-sensitive legacy remains; must be migrated after callback allocation is verified |
| Web/merchant/support finance screens | Primarily local models | Shared Upya-backed account service | Shared service added; screen migration remains |
| `integrations/upya_provider.py` | Unconfigured device stub | Upya Manage lifecycle | Preserved; Manage implementation remains |

## Known blocker

The repository does not contain evidence of the exact production payment reference accepted by the working provider-to-Upya callback. Until it is confirmed, USSD payment initiation and `/api/payment/confirmation` remain disabled. This is deliberate fail-closed behavior.

## Verified state, 2026-12-19

`python manage.py upya_verify` ran on the production server during the 1.15.0 release. Upya answered **401 AUTHENTICATION**
to `POST /api/v1/contracts/count`. The username and password are set on Render, so either they are wrong or API access is
not enabled for the account (Upya's reference gives one code for both). No sync has ever run in production.

To unblock:
1. Sign in at manage.upya.io with exactly the username and password saved as `UPYA_MANAGE_USERNAME` / `UPYA_MANAGE_PASSWORD`.
   Upya uses the same login for its API and its website; the username need not be an email address.
2. If that works, send Upya the message shown on HQ > Upya ("Message to send Upya").
3. After any change, HQ > Upya > Test connection. "Copy records" stays disabled until a test succeeds.

Once verified, HQ pages refresh the copy at most every 30 minutes while in use; no paid scheduler is needed. For refreshes
when nobody is using HQ, schedule `python manage.py upya_sync`.

## Contracts made in Tenga (1.17.0)

Approval in Tenga queues two creates: the customer (`POST /clients`), then the contract (`POST /contracts`), each carrying
`externalId = tenga:<application id>`. Every attempt searches Upya for that reference first, so a timeout never makes two.
They are sent in the background after the approval is saved, and retried while people use the pages that show them.

| Step | Where | Rule |
|---|---|---|
| Deal | HQ > Integrations > Phones and deals | HQ matches each phone to an Upya deal read live. Nothing is guessed |
| Same money | `linking.terms_problem` | The contract is held when the deal's total or deposit differs from what the customer accepted |
| Numbers | `linking.apply_to_tenga` | Upya's contract and PayG numbers are copied back |
| Phone | Upya | The IMEI must be DEPLOYED on this contract in Upya, with a scheduled locking date |
| Deposit | `linking.deposit_paid_in_upya` | Upya's `totalPaid` covers the upfront payment |
| Finished | `linking.complete_if_ready` | Only when every check passes; a merchant tap is never evidence |

Not done by Tenga, because the order our account needs is unconfirmed: signing, approving or attaching a phone to the
contract in Upya, sending payments to Upya, and any lock or unlock. People do these in Upya.

### Going live
1. Fix the login (above), then HQ > Upya > Test connection.
2. Copy records, so existing contracts are known. Link any approval that Upya already has.
3. Match the phones to Upya deals.
4. With the owner's go-ahead, set `TENGA_OPERATING_MODE=connected`, then `UPYA_WRITES_ENABLED=true`, on Render.
5. Send one real contract from HQ > Contracts to Upya and compare it with Upya before sending more.

### Turning it off
Set `UPYA_WRITES_ENABLED=false`. Queued work waits and nothing is lost. Contracts already made in Upya stay there.
