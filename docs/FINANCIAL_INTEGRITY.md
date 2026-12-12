# Financial integrity rules

Every kwacha Tenga shows must be explainable. These are the rules the code
enforces, and the test that guards each one. If you change money code, keep
the rule or change this document and its test in the same commit.

## 1. Where the numbers come from

| Figure | Source of truth | Tenga's role |
|---|---|---|
| Upya contracts, payments, balances, devices | **Upya** (`data.upya.io/api/v1`) | Read-only copy in `upya_sync` (UpyaContract, UpyaPayment, UpyaAsset). Never edited by Tenga. |
| Contracts sold through Tenga's own portal (`portal.PaymentContract`) | Tenga ledger: confirmed `PaymentTransaction` rows | Tenga posts these, under row locks, only after provider confirmation. |
| Signed agreement terms (`contracts.Contract`) | The signed contract | Never recalculated after signing. |
| Acquisition cost, opex, investor capital | Tenga's own records | Kept separate from Upya figures. |

Pages that show Upya data label each figure **Upya** (copied verbatim) or
**Derived** (computed by Tenga, with its formula shown). When no data has been
copied yet, pages say so: they never show `MWK 0` as if it were a real figure.
Tests: `upya_sync/tests.py` (verbatim figures, analytics definitions, empty state),
`cypress/e2e/12_upya_and_safety.cy.js`.

## 2. A payment is credited only when the provider confirms it

* **PayChangu portal webhook** (`portal/paychangu_webhook.py`) and **deposit
  webhook** (`contracts.views.contract_deposit_webhook`):
  * a webhook is a hint; credit happens only after PayChangu's verification API
    reports success **for the same amount** (exact match; missing or zero amount
    is held for review);
  * when `PAYCHANGU_WEBHOOK_SECRET` is set, unsigned or wrongly signed calls get 401;
  * with no PayChangu keys (mock mode) nothing is credited unless
    `PAYCHANGU_WEBHOOK_ALLOW_MOCK=true` (local/test only; hard-set to False in
    `settings_production.py`);
  * posting happens in one transaction with the transaction and contract rows
    locked, so repeated or concurrent callbacks cannot double-credit.
* The deposit **status poll** never marks a deposit paid in mock mode, and
  applies the same exact-amount check.
* **Airtel**: `AirtelCollectionService.apply_success` posts exactly once per
  retry chain (pre-existing, well tested). Receipts go to the customer only
  after the posting commits, once per payment.

Tests: `portal/tests_paychangu_webhook_safety.py`,
`contracts/tests.py::ContractDepositPaymentTests`, `payments/tests_airtel.py`,
`communications/tests.py`.

## 3. Existing obligations are never recalculated

* The daily and 30-day instalment are fixed at contract creation. Repayments
  reduce the balance; they do not shrink the instalment. (Before this fix the
  instalment was recomputed as remaining ÷ full term after each payment, so a
  customer paying the shown amount daily for 12 months had paid only ~63%.)
* The confirmed deposit counts toward the contract total **once**:
  `remaining = total − (amount_paid + confirmed deposit)`. (Before, customers
  effectively owed their deposit twice.)
* `python manage.py restore_contracted_instalments` repairs contracts whose stored
  instalment drifted below the signed agreement. **Dry run by default**; `--apply`
  only uses the signed `contracts.Contract` figures, never invents a price, and
  writes an `AuditLog` row (`contracted_instalment_restored`) with before/after.
  Run the dry run in production first and review the list before applying.

Tests: `portal/tests_balance_integrity.py`.

## 4. HQ actions cannot misstate money or devices

* **Release device** is refused unless the contract is completed **and** nothing
  remains. Release stops Tenga managing the device; the lock status is left for
  the lock provider to confirm (`provider_command_sent: false` in the audit).
* **Record resale**: resale proceeds are recovery income. They are recorded in
  the audit trail and are **not** added to the customer's `amount_paid`.
* Recovery actions save only the status, never a stale `amount_paid`.

Tests: `dashboard/tests_device_recovery_integrity.py`.

## 5. Device state

Tenga never reports a device as locked or unlocked unless the provider
confirmed it. Upya's contract status (`LOCKED`, `ENABLED`, …) and
`nextStatusUpdate` are shown as Upya reports them. Tenga issues **no** Upya
device-control commands.

## 6. Known gaps (not yet automated)

* There is no stored field for resale proceeds; they live in the audit log.
  A dedicated recovery-income ledger would make them reportable.
* Reconciliation between local `portal.PaymentContract` totals and Upya
  `totalPaid` is reported on the Upya connection page, not corrected
  automatically, by design: a human decides which side is wrong.
