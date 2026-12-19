# Tenga production status, 19 December 2026

What is proven, what is not, and who acts next. Update the dates when a line is tested again.

## Reconciliation with Upya (production, 15:53 UTC)

| | Contracts | Full price | Paid (Upya `totalPaid`) | Still owed |
|---|---|---|---|---|
| Signed, on | 15 | 20,292,542 | 3,234,271 | 17,058,271 |
| Signed, paid off | 3 | 2,109,960 | 170 | 0 |
| Cancelled | 1 | 1,034,910 | 144,900 | 890,010 (not counted) |
| Approved, not signed | 14 | 11,804,025 | 0 | 11,804,025 (not counted) |
| All | 33 | | 3,379,341 | |

- Confirmed payments: 338, MWK 3,128,181. The difference from `totalPaid`, MWK 251,160, is exactly one cash payment Upya
  holds as UNASSIGNED on one contract. Upya or HQ must assign or reject it there; Tenga only reports it.
- HQ marked all 33 contracts Real. Two of them are on the deal named "Airtel Test Deal" (one open, MWK 190,150 owed; one
  paid off with MWK 170 paid). HQ should confirm they are genuine, or mark them Test.
- Two contracts Upya calls paid off show no payments. Upya should say how they were closed.
- Copying twice gave the same totals. Counts are never written in code.

## Release status

| Entity | Status | Last proven | Blocker, owner, next step |
|---|---|---|---|
| Customers | Verified production read (33) | 19 Dec | |
| Contracts | Verified production read (33) | 19 Dec | |
| Payments | Verified production read (339) | 19 Dec | |
| Schedules | Verified production read (2,128) | 19 Dec | 7 signed contracts have no due dates. Ask Upya |
| Phones | Verified production read (24) | 19 Dec | Upya says they are managed by DeviceOne. Ask Upya |
| Products, deals, agents | Verified production read (16, 6, 7) | 19 Dec | |
| Price check against Upya | Built, tested with simulated replies | | Needs the first real deal |
| Create customer | Not authorised, never sent | | Owner go-ahead, then one real case |
| Create deal | Not authorised, never sent | | Owner go-ahead and `UPYA_DEALS_ENABLED` |
| Create contract | Not authorised, never sent | | After the first deal is verified; `UPYA_WRITES_ENABLED` |
| Sign, approve, attach a phone | Unavailable in Tenga | | Upya must confirm the order our account needs |
| Payment reconciliation | Verified production read | 19 Dec | The unassigned payment above |
| Device callback | Address answers; sender not verified | 19 Dec | Owner: Test callback URL. PayTrigger: signing rules |
| Lock and unlock | Unavailable | | API document, replacement key, Upya's answer, one test phone |

**Go / no-go:** reading, HQ totals and Beam: go. Every write to Upya and every device command: no-go until authorised.

## Who owns each figure

| Field | Owner | Tenga's copy |
|---|---|---|
| Price, balance, schedule, payments, contract state | Upya | `UpyaContract`, `UpyaPayment`, `UpyaSchedule`; never edited |
| Contract and PayG numbers | Upya | Copied back to the application |
| Phone on a contract | Upya | `UpyaAsset` |
| Offer, photos, proposed price | Tenga | Becomes a priced Upya deal, read back and compared |
| Application, identity checks, credit decision | Tenga | Never sent beyond the customer and contract fields |
| Commissions and payouts | Tenga | Evaluated from confirmed events |
| Real or Test | HQ | `UpyaContract.review` |

Contract field mapping: `docs/upya-mapping.md`.

## Upya calls

Base `data.upya.io`, sign-in by username and password. Upya documents no idempotency key and no rate limit, so Tenga
searches by its own reference before every create and never repeats a create blindly.

| Call | Documented | Tenga |
|---|---|---|
| `POST /{clients,contracts,payments,assets,products,deals,agents,schedules}/search` | Yes | In use, production |
| `POST /clients`, `POST /contracts`, `POST /deals` | Yes | Built, switched off |
| `/contracts/{n}/approve`, `/reject`, `/terms` | Yes | Not used; workflow unconfirmed |
| `POST /payments` | Yes | Not used. Airtel already reaches Upya; sending again would count money twice |
| `/assets/{serial}/sync` | Yes | Not used |
| Webhooks | Key-checked address built | Upya must be given the address and key |

## PayTrigger

| Capability | Status |
|---|---|
| Sign-in, device list, device status, lock, unlock, release | Undocumented to us; not built, shown as unavailable |
| Callback | Address ready: `tenga.emajinet.africa/pay/webhooks/paytrigger/`. Records field names only and changes nothing |

Details: `docs/PAYTRIGGER_CONNECTION.md`.

## Figures

Defined once in `upya_sync/reporting.py` (`DEFINITIONS`) and `dashboard/beam.py` (`METRIC_DEFINITIONS`), which HQ, Beam, the
investor view, exports and milestones share. Beam lists them under "How every figure is worked out". Days and hours are
Malawi time, taken from Upya's payment time. Change over time starts 19 December 2026, when daily closes began.

## Demo data

Local and test commands that create sample people, contracts or locks refuse to run on Render (`core/demo_guard.py`,
`core/test_demo_guard.py`). Contracts marked Test are excluded on the server from totals, Beam, exports and milestones
(`upya_sync/test_reporting.py`, `test_registers.py`, `test_cash.py`, `dashboard/test_beam.py`).

## Contracts Upya does not have, and stock money (1.21.0)

- TS-MW-54244512 and TS-MW-16641583 were made in Tenga, never activated, never paid on and never in Upya. They are hidden by
  `portal/migrations/0019`, not deleted: their applications read cancelled and the shop payouts are held. HQ > Integrations > Upya
  lists them with a Put back button. `portal/retire.py` refuses a contract that has money, was active or is in Upya.
- Customer payments come through Upya, so Overview judges payments by Upya's latest confirmed payment. PayTrigger is a separate row.
- Finance > Stock and cash: money in is Upya's, money out and the account balance are typed in by HQ. It moves no money.

## Watching it

- HQ > Integrations > Upya: last copy, errors, queue. Beam turns red when the copy is old.
- Render logs: `upya_sync_collection_crashed`, `portfolio_snapshot_failed`, `milestones_failed`.
- `python manage.py upya_check` and `python manage.py upya_outbox --status` read only.

## Going back

1. Set `UPYA_WRITES_ENABLED` and `UPYA_DEALS_ENABLED` to false. Queued work waits.
2. Redeploy the previous commit in Render. Migrations since 1.18.0 only add tables and columns, so older code still runs.
3. Records already in Upya stay there. Never restore sample figures.

## Message for Upya

> Account: Majinet, Malawi. Please confirm: 1. the steps and order to approve, sign and attach a phone to a contract by API;
> 2. why 7 signed contracts have no schedule; 3. how 2 contracts became PAIDOFF without payments; 4. what to do with one
> UNASSIGNED cash payment that is included in totalPaid; 5. whether DeviceOne or PayTrigger locks our Tecno, Infinix and
> itel phones, and whether you use the key of the PayTrigger team "Upya-Majinet"; 6. rate limits, and how webhooks are signed.
