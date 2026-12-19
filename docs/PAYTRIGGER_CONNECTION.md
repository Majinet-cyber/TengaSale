# PayTrigger connection (Tecno, Infinix and itel locking)

State on 2026-12-19: **built, switched off.** Tenga follows the PayTrigger Partner API document of
18 May 2026 (67 pages) and sends nothing it does not describe. Code: `tengasale/paytrigger/`.

## How PayTrigger locks
A phone carries an expiration time. When it passes, the phone locks by the company's lock rules.
A repayment update (3.3) moves the expiration forward and unlocks. There is no "lock now" call, so
Tenga's lock button reports "not supported" for PayTrigger instead of pretending.

Tenga keeps PayTrigger's expiration equal to Upya's access end (`nextStatusUpdate`). Upya stays the
record for contracts and money; Tenga only passes Upya's figures on.

## What is built
| Part | Document | Notes |
|---|---|---|
| Signing | 1.2 | HMAC-SHA256, upper hex, Base64. Checked against the document's Q&A example. |
| Client, all 26 calls | 3.1 to 3.26 | Reads retried on server errors, never on 510 (daily limit). Commands retried only if the connection was never made. |
| Callbacks | 3.5 | `/pay/webhooks/paytrigger/`. Signature checked; unsigned calls change nothing and get 40000. Repeats are stored once and answered 200. |
| Repayments | 3.3 | After each Upya copy, one update per new (total paid, access end). Customers behind on payments get none. |
| Payoff | 3.4 | Upya PAIDOFF queues a lock removal. |
| Handover | 3.1 | Pre-enrol with `preLockFlag=false` and the access end as expiration. Tecno, Infinix and itel profiles use PayTrigger once switched on. |
| Reconciliation | 3.12 | `manage.py paytrigger_reconcile`: reads only. Lists phones missing, locked while paid, wrong lock date, not removed after payoff, removed while owing. |
| Audit | | Every command is a `PayTriggerCommand` row written before sending, keyed so it is sent once, plus an `AuditLog` entry. The API key is never stored or logged. |

## Switches (Render > TengaSale > Environment). All off by default.
| Variable | Effect |
|---|---|
| `PAYTRIGGER_API_KEY` | The key. Never in chat, code or a screenshot. Replace the one seen in a picture. |
| `PAYTRIGGER_ENABLED=true` | Reads, reconciliation, verified callbacks. Changes no phone. |
| `PAYTRIGGER_TEST_IMEIS` | Comma-separated test phones that may receive commands while live is off. |
| `PAYTRIGGER_REPAYMENT_SYNC=true` | Queue repayment updates and removals from Upya. Held unless commands are allowed. |
| `PAYTRIGGER_LIVE_COMMANDS=true` | Send commands to customers' phones. Only after the steps below and the owner's approval. |
| `PAYTRIGGER_BASE_URL` | Leave blank for the documented address outside India. |

## Before live commands
1. Ask Upya whether it uses this key. The portal account is the shared "Upya-Majinet" team, and Upya's
   records name "DeviceOne" as the manager of every phone. Two systems sending updates can lock a customer who has paid.
2. Send Render's outbound IP addresses to the PayTrigger account manager (the IP whitelist is mandatory).
3. Add the new key and `PAYTRIGGER_ENABLED=true`, then run `manage.py paytrigger_check` (licences, reads only).
4. Set the callback address in Developer Management and press Test callback URL. HQ > Integrations > PayTrigger shows it.
5. Run `manage.py paytrigger_reconcile` and clear the differences with Upya.
6. Put one test phone in `PAYTRIGGER_TEST_IMEIS` and walk enrol, repayment, remove on it.
7. Then, with the owner's approval, `PAYTRIGGER_REPAYMENT_SYNC=true` and `PAYTRIGGER_LIVE_COMMANDS=true`.

## Not verifiable from the document
- Number format for decimal amounts in the signed text. MWK amounts are whole, which avoids it; check a decimal amount in Developer Management > API Debugging before relying on one.
- That callbacks are signed with the same method as requests. The document shows a `sign` header and says to sign the body; the first signed test call will confirm it (HQ shows "Signed" or "Not proven").
