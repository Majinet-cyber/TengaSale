# Tenga hardening — delivery report (December 2026)

Branch: `hardening/upya-truth-money-safety` (from `feature/tengasale-mvp` @ 02baeb3).
Repository: `Majinet-cyber/TengaSale`. No other repository was touched.

## 1. What was wrong and is now fixed

Each item has a regression test that failed on the old code.

| # | Problem (before) | Effect on customers / Tenga | Fix (commit) |
|---|---|---|---|
| 1 | PayChangu portal webhook credited payments without PayChangu keys (mock mode verifies everything as success), ignored signatures when present but invalid, and did not check the verified amount. | Anyone who knew a payment reference could credit a contract. | Verification-gated, exact amount, mandatory signature when configured, locked atomic posting (b69839d). |
| 2 | Deposit webhook had the same mock-mode hole, skipped the amount check when the amount was 0/missing, and the **status poll** marked deposits paid in mock mode. | A merchant opening the deposit status page could complete a contract without the deposit being paid; commissions followed. | Same rules as #1 for both paths (05548db). |
| 3 | After every repayment the daily instalment was recalculated as remaining ÷ full term. | Paying the shown amount daily for 12 months collected only ~63%; the contract never ended. | Instalment fixed at signing; repair command (189d325). |
| 4 | The confirmed deposit was not counted toward the contract total. | Customers owed their deposit twice. | `remaining = total − (repayments + confirmed deposit)` (189d325). |
| 5 | Didit identity-verification gate was not enforced on the approval screen actually in use. | Applications could be approved without KYC when KYC is mandatory. | Gate + HQ override with written reason, audited (fbec628). |
| 6 | HQ "Release device" worked for any contract via a crafted request and marked the device unlocked without any provider command. | Unpaid devices could be released; screens claimed an unlock that never happened. | Requires completed + fully paid; never claims an unlock (87f5657). |
| 7 | HQ "Record resale" added resale proceeds to the customer's `amount_paid`. | Customer history showed money they never paid. | Proceeds recorded in audit only; no stale `amount_paid` overwrite (87f5657). |
| 8 | Airtel-confirmed payments (the live provider) sent no receipt. | Customers got no confirmation SMS/email. | Receipt after commit, once per payment (486e56e). |
| 9 | Airtel readiness compared the callback URL to one hard-coded host. | Readiness reported "not ready" on any other host. | HTTPS + exact path (+ host if pinned) (486e56e). |
| 10 | `/sales/applications/` crashed for every underwriter. | Underwriters could not open their application lists. | Fixed (b11deab). |
| 11 | The underwriting summary step asked for the Earnings payout PIN and redirected to the payout page. | Underwriters with an Earnings PIN could not continue a review. | Removed (b11deab). |
| 12 | Empty Upya portfolio showed "MWK 0 collected today". | A made-up figure. | Single plain empty state (cf40a06). |

The full money rules are in [`FINANCIAL_INTEGRITY.md`](FINANCIAL_INTEGRITY.md).

## 2. Upya as the source of truth

**Built:** new Django app `upya_sync` (caef71b). It is **read-only**; there is no code path that calls an Upya write endpoint.

**Endpoints used** (from Upya's published OpenAPI, saved at `docs/upya-openapi-v1.yaml`; nothing invented):

* `POST /api/v1/{clients|contracts|assets|payments}/search`: `{query, page, perPage≤5000, select, sort}`, paged by `paging.pages`
* `POST /api/v1/{collection}/count`
* `GET /api/v1/contracts/{contractNumber}`, `/clients/{clientNumber}`, `/assets/{serialNumber}`
* Webhook receiver at `/integrations/upya/webhook/` (Upya Settings › Webhooks; scopes `contracts.all`, `payments.all`, `assets.all`)

**Fields copied verbatim**

* Contracts: `totalCost`, `totalPaid`, `remainingDebt`, `unUsedBalance`, `status`, `nextStatusUpdate`, `nextDueDate`, `pricingSchedule.{upfrontPayment, upfrontDays, recurrentPayment, minPayment, freq}`, `loanSchedule.{costOfGoods, duration}`, `periodsPaid`, `periodsLeft`, `signingDate`, client, agent, product, deal, asset `serialNumber` / `paygNumber`.
* Payments: `amount`, `currency`, `date`, `status`, `transactionId`, `paymentReference`, `operator`, `isDownPayment`, `days`, contract number.
* Assets: `status`, `lockable`, `licenseProvider`, `nextLockingDate`, `purchasePrice`, `bookValue`, product, manufacturer.

**Sync**

* `python manage.py upya_sync` runs incrementally (`updatedAt ≥ last success − 15 min`; payments over a rolling 45-day window). `--full` reloads everything.
* Retries with backoff on 429/5xx/timeouts (honours `Retry-After`).
* Each page is atomic and idempotent (contract number, serial, payment fingerprint).
* Only one sync runs at a time; a run stuck for more than 30 minutes is closed.
* Each run is recorded (`UpyaSyncRun`), and a manual refresh is audited.

**Webhooks** require an API key or Basic auth (503 when not configured, 401 when wrong). They are de-duplicated by delivery ID and treated as triggers: Tenga re-reads the contract from Upya rather than trusting pushed figures.

**HQ pages:**

* `/hq/integrations/upya/` (connection health): counts, last refresh, staleness (>3 h), run history, webhook deliveries, and Tenga-vs-Upya discrepancies.
* `/hq/portfolio/upya/` (portfolio): collections today, this week and this month; active, locked and paid-off counts; at-risk share; capital deployed and recovered; 7/30/90-day expected collections (labelled as a forecast); by device and by term; needs-attention list.
* Every figure is marked as an Upya value or a derived value with its formula.

## 3. What is NOT done, and what is needed from you

| Item | Status | Needed |
|---|---|---|
| Live Upya sync | **Not verified.** No Upya credentials exist in this environment; all Upya tests use mocked responses. | Set `UPYA_MANAGE_USERNAME` / `UPYA_MANAGE_PASSWORD` (an Upya web user with API access) on the Tenga server, then run `python manage.py upya_sync --full` once and check `/hq/integrations/upya/`. |
| Upya webhooks | Receiver built and tested; not registered in Upya. | Set `UPYA_WEBHOOK_API_KEY`, then add the webhook in Upya with the same key. |
| Scheduled sync | Not created. | Render cron job: `python manage.py upya_sync` every 30 minutes. |
| Production deploy | **Not deployed.** `tenga.africa` and `tengasale.onrender.com` return 503. The Tenga Render service is not in the Render workspace available to this session, which contains only circuitcity; that workspace's "Tenga" Postgres has no Tenga tables. | Access to the Tenga Render service, or deploy from your account after merging. |
| Instalment repair | Command ready, **not run** against production data. | After deploying: `python manage.py restore_contracted_instalments` (dry run), review, then `--apply`. |
| Resale proceeds ledger | Proceeds go to the audit log only. | Decide whether you want a recovery-income ledger. |
| Git author | Commits use the machine's git identity (`Your Name <you@example.com>`). | Amend before pushing if you want your own name on them. |

## 4. Tests

* **pytest:** the full Django suite runs under pytest (`pytest.ini`, `requirements-dev.txt`). New guard suites:
  * `portal/tests_paychangu_webhook_safety.py`
  * `portal/tests_balance_integrity.py`
  * `dashboard/tests_device_recovery_integrity.py`
  * `upya_sync/tests.py`
  * new cases in `contracts/tests.py`, `communications/tests.py` and `applications/tests_didit.py`
* **Baseline before this work:** 1,513 tests, 31 failures and 1 error. Each was triaged:
  * real bugs were fixed (items 10 and 11, the deposit flow, receipts and readiness above);
  * tests that asserted markup from an intentional redesign were updated to assert the same guarantee on the new markup.
* **Cypress** (`cypress/e2e/11_mobile_excellence.cy.js`, `12_upya_and_safety.cy.js`): 31 tests, all passing locally against a seeded dev server.
  * Every role's key pages are checked at 320, 360, 375, 390, 412, 430, 768 and 1280px: no sideways scroll, no developer jargon, 44px touch targets.
  * They also cover Upya page honesty, HQ-only access, webhook refusal and the double-tap guard.
  * Screenshots at 360 and 390px are committed in `cypress/screenshots/11_mobile_excellence.cy.js/after/`.
  * On Windows with GPU sandboxing, run with `ELECTRON_EXTRA_LAUNCH_ARGS="--no-sandbox --disable-gpu --disable-gpu-sandbox --in-process-gpu" npx cypress run --browser chrome`.
* **CI:** `.github/workflows/django-migrations.yml` now also runs the money/security guards and then the full pytest suite on every push and PR.

## 5. Safety boundaries kept

* No Upya write endpoints are called.
* No real payment, lock or unlock was made.
* No production credentials were read or rotated.
* No database was reset and no data was deleted.
* No metric or testimonial was invented.
* No assertion was weakened to make a test pass.
* Two tests (`test_create_checkout_success` and `test_phone_validation_required`) covered the in-page deposit checkout. That code had been unreachable since deposits moved to the `/pay/` portal, and it was deleted. Those two tests were replaced by a handoff test and six deposit-webhook safety tests.
