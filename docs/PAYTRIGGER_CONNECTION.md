# PayTrigger connection (Tecno, Infinix and itel locking)

State on 2026-12-19: **not connected**. The owner has portal access; Tenga makes no PayTrigger calls.

## Known
- On 2026-12-19 the portal's callback address was empty, so adding Tenga's replaces nobody's. Still tell Upya first: the
  account is shared with them.
- Upya's own phone records name "DeviceOne" as the manager of every phone, not PayTrigger. Ask Upya which of the two
  really locks our Tecno, Infinix and itel phones.
- An API key was visible in a screenshot. Treat it as exposed and have it replaced, once Upya confirms what uses it.
- The portal account is the "Upya-Majinet" team, and Upya lists Paytrigger among its own license providers. Upya probably
  locks these phones with this same key. Confirm with Upya before Tenga sends any lock or unlock: two systems commanding
  one phone can lock a customer who has paid.
- **Do not press "Reset API key"** until Upya confirms it does not use the key.
- Callbacks are POST requests, sent on device activation, update and removal, signed with the API key. The signing method
  is not stated on the page.
- No public API reference was found (searched 2026-12-19).

## Set up
HQ > Integrations > PayTrigger shows which of these steps are done. A saved key is shown as "not tested", never as connected.

1. Owner adds `PAYTRIGGER_API_KEY` in Render > TengaSale > Environment. Never in chat, code or a screenshot.
2. Callback address: `tenga.emajinet.africa/pay/webhooks/paytrigger/`. Use "Test callback URL" first, not Submit. Tenga
   records the header and field names of the test (never values) in the audit log, which shows how calls are signed.
3. Owner sends the API document from the portal (Help, or Developer Management > Api Debugging).

## Needed from PayTrigger or Upya
- Base address, and the request fields for device list, device status, lock, unlock and release.
- Signing method: algorithm, which fields, their order, timestamp and replay rules.
- Callback body for each event, and retry rules.
- Whether Upya uses this key, and whether PayTrigger can issue a second one for Tenga.
- One test phone that may be locked.

## Build order once documented
Read-only device status, then verified callbacks, then lock/unlock on the test phone only, then live with owner approval.
