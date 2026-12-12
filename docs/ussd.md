# Tenga USSD (`*384*34#`, Africa's Talking)

## Menu

```text
TENGA
1. Kulipila / Pay
2. Account yanga / Balance
```

All screens are bilingual (Chichewa first, English second) and are returned as `text/plain` `CON …` / `END …`.

### 1. Pay
Amount → account number (Upya contract reference) → confirm screen (amount and reference only; no name or balance) → `END` "Airtel Money will ask for your PIN shortly".

- Tenga never asks for, receives or logs the mobile-money PIN. Airtel prompts for it on the handset.
- Confirming creates one durable `USSDPaymentIntent` (idempotency key `ussd:{session_id}`). The HTTP request does **not** call Airtel; `tenga_worker` initiates it.
- The intent is only `ALLOCATED` after Airtel reports SUCCESS (transaction enquiry) **and** Upya `checkStatus` returns ACCEPTED for that provider transaction. USSD events and "pending" screens are never treated as proof of payment.
- **Off by default.** Pay ends with "USSD payment is not available yet" unless *all* of these hold:
  - `USSD_PAYMENTS_ENABLED=true`
  - `UPYA_AIRTEL_REFERENCE_FIELD=reference` (confirmed with Upya: the Airtel collection field Upya reads the contract number from)
  - Airtel collections are enabled in `AirtelConfig`.

### 2. Balance
Account number → entitlement check (the caller's number must be the contract's mobile in Upya, or one of the caller's own Upya contracts) → `END` with Upya's balance, amount due and "As of" time.

- "Not found" and "not yours" return the same message, so the menu cannot be used to discover accounts.
- The same snapshot is queued once as an SMS (dedupe key `ussd-balance:{session_id}`) when `USSD_BALANCE_SMS_ENABLED=true`.
- Figures come only from Upya. If Upya is unreachable the caller gets "try again"; nothing is calculated locally.

## Robustness

| Concern | Control |
|---|---|
| Session hijack | Session is locked (`select_for_update`) and bound to the first caller and service code; a different number or code ends the session. |
| Expiry | `USSD_SESSION_TTL_MINUTES` (default 10). |
| Provider retries / replay | Identical `text` for the same session returns the stored last response without re-running side effects. |
| Rate limits (DB-backed, survive process restarts) | `USSD_BALANCE_RATE_LIMIT` per caller per hour, `USSD_REFERENCE_RATE_LIMIT` per reference per hour, `USSD_FAILED_LOOKUP_LIMIT` failed lookups per caller per hour. |
| Wrong service code | Rejected when `USSD_SERVICE_CODE` is set. |
| Audit | `USSDSessionLog` stores a masked number (`26599***123`), correlation ID, outcome and latency. No PINs, no full numbers. |

## Callback authentication

Africa's Talking does not sign USSD/SMS callbacks. Tenga uses the controls AT documents for this situation:

- a secret query token: register the callback URL as `https://<host>/api/ussd/?token=<AFRICASTALKING_CALLBACK_TOKEN>` (constant-time comparison), and/or
- a source-IP allowlist: `AFRICASTALKING_CALLBACK_IPS`.

If neither is configured, callbacks are accepted only when `DEBUG=True`. Unauthenticated menu requests in production receive only the "not available" screen. CSRF exemption applies to the three external endpoints only.

## Configuration

```text
USSD_ENABLED=true
USSD_PROVIDER=africastalking
USSD_SERVICE_CODE=*384*34#
USSD_SESSION_TTL_MINUTES=10
USSD_BALANCE_RATE_LIMIT=5
USSD_REFERENCE_RATE_LIMIT=10
USSD_FAILED_LOOKUP_LIMIT=3
USSD_BALANCE_SMS_ENABLED=true
USSD_PAYMENTS_ENABLED=false          # keep false until the blocker below is closed
UPYA_AIRTEL_REFERENCE_FIELD=         # set to "reference" only after Upya confirms it
USSD_PAYMENT_MIN_MWK=100
USSD_PAYMENT_MAX_MWK=1000000
USSD_INTENT_TTL_SECONDS=180
USSD_ALLOCATION_TIMEOUT_MINUTES=60
AFRICASTALKING_CALLBACK_TOKEN=<long random secret>
AFRICASTALKING_CALLBACK_IPS=         # optional, comma-separated
```

## Payment blocker (must be closed before enabling Pay)

The existing Airtel callback goes to Upya, and Upya allocates the payment. Tenga puts the Upya contract number in the Airtel collection payload's `reference` field (`transaction.id` remains Tenga's internal reference, so Tenga's own matching is unchanged). **Upya has not yet confirmed that `reference` is the field it reads.** Until it does, `UPYA_AIRTEL_REFERENCE_FIELD` stays empty and Pay fails closed. Do not repoint the Airtel callback.

## Troubleshooting

- "We cannot reach accounts": check Upya credentials and latency in logs (search the correlation ID).
- "No account found": confirm the contract's mobile in Upya matches the caller's normalized `265…` number.
- Intent stuck in `REVIEW`: open HQ → USSD & SMS → USSD payments; the `last_error` explains why (timeout, rejected allocation, no provider ID). Resolve against Airtel and Upya statements; do not mark it allocated by hand.
