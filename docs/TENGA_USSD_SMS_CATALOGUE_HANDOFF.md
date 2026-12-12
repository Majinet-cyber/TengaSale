# Handoff: USSD, SMS, unified catalogue and quote service (2026-12-11)

Branch: `hardening/upya-truth-money-safety` (not committed, not deployed). Your earlier uncommitted edits to `portal/services.py`, `portal/tests_paychangu_webhook_safety.py` and `portal/tests_payment.py` were left as they were.

## 1. Readiness

| Area | Implemented | Local tests | Sandbox tested | Waiting for external config | Live verified |
|---|---|---|---|---|---|
| USSD menu `*384*34#` (Balance) | ✅ | ✅ | ❌ | AT callback URL with `?token=`; `USSD_ENABLED`; `AFRICASTALKING_CALLBACK_TOKEN` | ❌ |
| USSD Pay (intent → Airtel → Upya allocation) | ✅ | ✅ (mocked Airtel/Upya) | ❌ | **Blocker:** Upya must confirm which Airtel field it reads the contract number from, then set `UPYA_AIRTEL_REFERENCE_FIELD=reference` and `USSD_PAYMENTS_ENABLED=true` | ❌ |
| USSD events endpoint | ✅ | ✅ | ❌ | Register events URL in AT | ❌ |
| AT SMS adapter + durable outbox + worker | ✅ | ✅ | ❌ | `AFRICASTALKING_*`, `SMS_ENABLED=true`, a running `tenga_worker` | ❌ |
| SMS delivery reports | ✅ | ✅ | ❌ | Register DLR URL in AT | ❌ |
| HQ "USSD & SMS" view, safe retry | ✅ | ✅ | n/a | — | ❌ |
| Catalogue (draft/published), HQ Products & Pricing | ✅ | ✅ | n/a | Price fix for itel P80 (below) | ❌ |
| Server-side Decimal quote service | ✅ | ✅ | n/a | — | ❌ |
| Landing: real photos, published offers only | ✅ | ✅ + browser | n/a | — | ❌ |
| Merchant picker, underwriter device card/quote snapshot | ✅ | ✅ + browser (merchant) | n/a | — | ❌ |

Nothing was sent to Africa's Talking, Airtel or Upya from this work. No messages, debits or provider registrations were made.

## 2. Callback table

There are four separate callbacks. Use the exact routes below; full URLs should be written only after the production host is confirmed.

| Callback | Route | Who calls it | Auth | Notes |
|---|---|---|---|---|
| Airtel collection result | `/api/payments/airtel/callback/` | Airtel → **Upya** (unchanged) | existing | **Do not repoint.** Tenga learns outcomes through the Airtel transaction enquiry API. |
| USSD session | `/api/ussd/?token=<secret>` | Africa's Talking | query token and/or IP allowlist | `text/plain` CON/END |
| USSD events (end-of-session) | `/api/ussd/events/?token=<secret>` | Africa's Talking | token required (403 otherwise) | Stored for audit, deduplicated; never treated as proof of payment |
| SMS delivery reports | `/api/sms/delivery-reports/?token=<secret>` | Africa's Talking | token required | Duplicate and out-of-order reports never downgrade a status |

## 3. Environment variables

```text
# USSD
USSD_ENABLED=true
USSD_PROVIDER=africastalking
USSD_SERVICE_CODE=*384*34#
USSD_BALANCE_SMS_ENABLED=true
USSD_PAYMENTS_ENABLED=false
UPYA_AIRTEL_REFERENCE_FIELD=
# optional tuning: USSD_SESSION_TTL_MINUTES, USSD_BALANCE_RATE_LIMIT, USSD_REFERENCE_RATE_LIMIT,
# USSD_FAILED_LOOKUP_LIMIT, USSD_PAYMENT_MIN_MWK, USSD_PAYMENT_MAX_MWK,
# USSD_INTENT_TTL_SECONDS, USSD_ALLOCATION_TIMEOUT_MINUTES

# Africa's Talking
AFRICASTALKING_ENVIRONMENT=sandbox      # or live
AFRICASTALKING_USERNAME=sandbox         # live: majinet
AFRICASTALKING_API_KEY=<secret>
AFRICASTALKING_SENDER_ID=               # only if AT has approved one
AFRICASTALKING_TIMEOUT_SECONDS=10
AFRICASTALKING_CALLBACK_TOKEN=<long random secret>
AFRICASTALKING_CALLBACK_IPS=            # optional
SMS_PROVIDER=africastalking
SMS_ENABLED=true
```

Config validation refuses mismatched sandbox and live settings (for example, the sandbox environment with a non-`sandbox` username). While SMS is misconfigured, messages are stored as **Pending config** and are never reported as sent.

## 4. Worker

Run one long-lived worker alongside the web service:

```
python manage.py tenga_worker            # loop, every 5 s (--interval)
python manage.py tenga_worker --once     # one pass, e.g. from a Render cron job every minute
```

Each pass does the following:
- dispatches SMS that are due, with bounded retries (3 attempts; backoff of 30 s, 2 min, then 10 min)
- moves stale `sending` claims to **Unknown**, never resending blindly
- expires stale OTPs and reminders
- initiates queued USSD payment intents
- tracks Airtel results and Upya allocation
- prunes rate-limit rows

On Render, add a **Background Worker** with start command `cd tengasale && python manage.py tenga_worker`, using the same environment group as the web service.

To check SMS configuration without sending anything:
```
python manage.py sms_check
```
To send one test message (only to a number you own; requires `--yes`):
```
python manage.py sms_check --send-test 265XXXXXXXXX --yes
```

## 5. Deploy steps (when authorized)

1. Merge and push the branch. The existing `build.sh` runs `migrate`. New migrations:
   - `payments/0015_ussd_sms_outbox`
   - `communications/0002_ussd_sms_outbox`
   - `deals/0008_catalogue_publication_and_quotes`, which publishes existing live offers but keeps conflicting-price deals as drafts
2. Add the environment variables above (keep `USSD_PAYMENTS_ENABLED=false`).
3. Create the background worker.
4. In the AT dashboard (sandbox first), set the three callback URLs with `?token=`.
5. Sandbox test on the AT simulator: Balance for a test contract; confirm the on-screen figures match Upya and one SMS is queued.
6. Switch to live (`AFRICASTALKING_ENVIRONMENT=live`, live username and key), then test Balance from one staff handset.

## 6. Catalogue and pricing

- One catalogue (`DeviceDeal`) with **Draft** and **Published** states. Merchants, underwriters and the public site see only published, sellable offers.
- **HQ → Products & Pricing** (`/tengasale/hq/products/`) is where HQ edits price and plan. It shows a live server quote, version history and audit, and rejects stale edits.
- **Quote service** (`deals/quote.py`) uses Decimal arithmetic throughout:
  - total = cash × multiplier
  - deposit = total × percentage (the deposit is part of the total)
  - the base instalment is whole kwacha; the final instalment absorbs the rounding
  - deposit + instalments = total, exactly
  - nothing falls back silently to 13%, 2.5× or daily
- Existing contracts and stored quote snapshots are unchanged.
- `seed_tengasale` now only creates missing products, as drafts. It never overwrites HQ edits and never deletes anything.

### Action needed: itel P80 price conflict
Production has `cash_price = 770,000` and `default_cash_price = 77,000`, about 10× apart. Quotes used the 77,000 figure. The deal is now shown as **Not on sale** and kept off the merchant and public catalogue until HQ saves one correct price in Products & Pricing.

## 7. SMS changes worth knowing

- Every SMS goes through the outbox. Each message has a dedupe key, so the same OTP, receipt or reminder is never queued twice.
- The portal no longer sends a second, direct Twilio payment receipt; one receipt now goes through the outbox.
- The receipt and balance templates use only Upya figures. Locally derived "days covered" and "paid through" values were removed. Upya also sends its own payment receipts, so consider whether Tenga's receipt is still needed.
- The balance SMS goes only to the caller who passed the entitlement check. A third party paying for someone else never receives the holder's balance.

## 8. Asset manifest

**Product photos** (`static/img/devices/{key}-480.webp`, `-800.webp`). Sources are recorded in `deals/device_media.py`.

| Key | Source page | Notes |
|---|---|---|
| samsung-galaxy-a17 | samsung.com/africa_en Galaxy A17 Light Blue (SM-A175F) | The 5G variant looks almost identical; confirm which is stocked |
| tecno-spark-50 | tecno-mobile.com/gh SPARK 50 (KN4) | Not valid for SPARK 50C or 5G |
| itel-p80 | itel-life.com POWER 80 | itel files the P80 under POWER 80 |

These are manufacturer marketing images. Confirm the usage terms with each brand or distributor before a public launch.

**Brand logos** (`static/img/brands/{itel,samsung,tecno}.svg`) are vector files rendered through one component (`tenga_catalog` template tags and `deals/brand_utils.py`). They predate this work (commit c45cb77), and their origin is not recorded in the repo. Confirm them against each brand's official kit.

## 9. Tests and checks run

See section 10 for the latest run. Other checks:
- `manage.py check` passed; only the pre-existing W003 warning appears.
- `makemigrations --check` found no changes.

Browser checks used a scratch copy of the database (your `db.sqlite3` was not touched):
- No horizontal overflow at 320 px on the landing page, Products & Pricing, the price editor or USSD & SMS.
- 1366 px desktop layout checked.
- The merchant picker at 390 px has no overflow, and every touch target is ≥ 44 px.

Fixes made during the browser checks:
- quote rows split into two columns by a global `dl` rule
- elements with the `hidden` attribute still showing
- a 2 px grid overflow
- a missing "Not on sale" badge

**Screenshots:** captured in the session's browser pane, but no image files are included. Playwright isn't installed, and headless Edge rendered the landing hero blank, so those files were discarded. No "before" screenshots exist, because the branch was not switched.

## 10. Latest test run

(filled in below)
