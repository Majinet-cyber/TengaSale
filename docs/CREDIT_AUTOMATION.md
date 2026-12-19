# Credit automation

HQ > Credit > Credit automation. Starts in **Shadow at 70%**.

| Mode | What happens |
|---|---|
| Manual | Nothing is assessed. People decide everything. |
| Shadow | The automatic share is assessed and recorded. An underwriter still decides every application and is not shown the result. |
| Live | Applications passing every check are approved. Everything else goes to a person. Nothing is declined automatically. |

The percentage only picks which applications are assessed (a fixed bucket from the application number). It cannot make an
application qualify.

## Before Shadow says anything useful
HQ must publish a credit policy. Every limit starts empty, and an empty limit always answers "needs a person".
With "Income confirmed by a person", a new submission cannot pass, because nobody has confirmed income yet. Choosing
"Income the customer declared" is HQ's decision to accept unverified income.

## Switching on Live
1. Legal review of Malawi lending, privacy and automated-decision rules, recorded by the owner.
2. Enough Shadow results: at least 30 decisions on each route, and the disagreements read one by one.
3. A complete published policy, and all three risk limits set on the page.
4. The owner sets `CREDIT_AUTOMATION_LIVE_ALLOWED=true` on Render.
5. A security administrator selects Live, types APPROVE LIVE and gives a reason. Start with a small share.

## Stopping
- **Pause now** works at once, needs no password, and also covers submissions already queued.
- Or select Shadow or Manual, or remove the Render setting. Each stops live approval from the next submission.
- Approvals already made stand; review them in the decision record. Records and change history are never deleted.

## Replaced
The old "Auto-Approval Engine" page was removed. It approved in bulk, treated unaffordable repayments as a warning only, and
its fraud check read a field that does not exist, so it always passed. Production shows it was never used (0 approvals).
