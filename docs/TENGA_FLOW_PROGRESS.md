# Tenga Flow: progress

Design layer: `static/css/tenga-flow.css` (`tf-` classes). Progress cloth: `core/weave.py`.
Status words: `applications/lifecycle.py`. Bump `?v=` in `templates/base/base.html` on every CSS change.

## Released
**1.4.0 (2026-12-15)**
- Landing: solar scene, product uses, woven finish
- Merchant home, Deals (all storage options, plans, compare), customers, earnings, notifications
- Applications: list with search, detail, corrections, submitted, stepper, customer and device steps
- Activation and completion pages
- Tenga Momentum: points from verified records only, no money, HQ rules page

**1.5.0**
- Underwriter: queue with longest wait, case search and paging, sent-back list, evidence panel, desktop navigation
- HQ: period picker, filter row, empty charts, clearer portfolio labels
- Update notice wording; fast password hasher under pytest (tests only)

**1.5.1**
- The Weave and the review stepper mark a step only when its answers exist, not because it was passed
- Missing income or repayment reads "Cannot be worked out yet", never "High Risk"; missing amounts read "Not set"
- KYC, location, work, review, signature, IMEI and contract detail checked at 390px and corrected

## Outstanding
- [ ] Underwriter review steps 2 to 6: deeper restyle (checked and corrected, not rebuilt)
- [ ] Remaining HQ tool pages (reports, people, devices, system health, audit) reviewed one by one
- [ ] Login and recovery pages against the new style
- [ ] Full width sweep (320, 360, 390, 430, 768, 1024, 1440, 1920) with before/after screenshots
- [ ] Cypress run; keyboard and screen-reader pass

## Blocked or needs a decision
- SMS: not sending until the provider is configured. Messages wait as "Pending Config".
- USSD: no shortcode until the provider authorises one.
- Spin & Win and the weekly jackpot are on by default (`SpinConfig.is_enabled`). The brief says financial
  rewards stay off until funded and authorised. Production settings were not changed; HQ must decide.
- Airtel callback has no signing secret set in the development environment (payments.W003).
