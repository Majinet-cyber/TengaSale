"""
PayTrigger (Transsion: Tecno, Infinix, itel) device lock provider.

Maps Tenga's lock actions onto the documented Partner API (18 May 2026) through paytrigger.services:
* enrol    -> 3.1 pre-enrol the IMEI, expiring at the contract's access end (never lock at once)
* unlock   -> 3.3 repayment update to Upya's access end; PayTrigger unlocks and moves the lock date
* release  -> 3.4 remove the lock once active, or 3.2 unenrol a phone not yet activated
* status   -> 3.11 query lock state
* lock     -> not offered: PayTrigger has no lock-now call. A phone locks when its expiration passes.

Commands that would change a phone are held (not sent) unless PAYTRIGGER_LIVE_COMMANDS is on or the
phone is in PAYTRIGGER_TEST_IMEIS. A held command is reported as not done, with held=True, so the
profile keeps its real state instead of showing a failure.
"""

from services.device_lock.base import DeviceLockProvider, normalised_result

PROVIDER_NAME = "paytrigger"


class PayTriggerProvider(DeviceLockProvider):
    provider_name = PROVIDER_NAME

    def _result(self, cmd, done_status, action):
        from paytrigger.models import PayTriggerCommand as C

        if cmd is None:
            return normalised_result(success=False, provider=PROVIDER_NAME, message=f"Nothing to send for {action}.",
                                     error=f"{action}: no data to send")
        result = normalised_result(
            success=cmd.status == C.ST_SENT, provider=PROVIDER_NAME, status=done_status if cmd.status == C.ST_SENT else None,
            message={C.ST_SENT: f"PayTrigger accepted the {action}.",
                     C.ST_HELD: f"{action.capitalize()} held: PayTrigger commands are switched off in Tenga.",
                     C.ST_UNKNOWN: "The network failed after sending. Check PayTrigger before trying again.",
                     }.get(cmd.status, cmd.response_message or f"PayTrigger refused the {action}."),
            raw_response={"command": cmd.pk, "status": cmd.status, "code": cmd.response_code},
            error=None if cmd.status == C.ST_SENT else (cmd.response_message or cmd.status))
        result["held"] = cmd.status in (C.ST_HELD, C.ST_UNKNOWN)
        return result

    @staticmethod
    def _upya(lock_profile):
        from upya_sync.models import UpyaContract

        return UpyaContract.objects.filter(serial_number=lock_profile.imei).order_by("-signing_date").first()

    def enroll_device(self, lock_profile):
        from paytrigger import services

        upya = self._upya(lock_profile)
        expiration = upya.next_status_update if upya else None
        try:
            cmd = services.enroll(lock_profile.imei, expiration=expiration,
                                  order_num=upya.contract_number if upya else "")
        except ValueError as exc:
            return normalised_result(success=False, provider=PROVIDER_NAME, message=str(exc), error=str(exc))
        return self._result(cmd, "enrolled", "enrolment")

    def lock_device(self, lock_profile, reason=None):
        message = ("PayTrigger has no lock-now call. The phone locks by itself when its expiration passes; "
                   "Tenga keeps that date equal to Upya's access end.")
        result = normalised_result(success=False, provider=PROVIDER_NAME, message=message, error="Not supported by PayTrigger")
        result["held"] = True
        return result

    def unlock_device(self, lock_profile, reason=None):
        from paytrigger import services

        upya = self._upya(lock_profile)
        if upya is None:
            return normalised_result(success=False, provider=PROVIDER_NAME, message="No Upya contract for this IMEI.",
                                     error="No Upya contract")
        cmd = services.sync_repayment(upya)
        if cmd is None:
            return normalised_result(success=False, provider=PROVIDER_NAME,
                                     message="Upya shows no paid-up access, so there is nothing to unlock to.",
                                     error="Customer not paid up in Upya")
        return self._result(cmd, "unlocked", "repayment update")

    def release_device(self, lock_profile, reason=None):
        from paytrigger import services
        from paytrigger.client import PayTriggerClient
        from paytrigger.models import PayTriggerDevice

        imei = lock_profile.imei
        device = PayTriggerDevice.objects.filter(imei=imei).first()
        if device and device.server_state in (500, None) and not device.active_time:
            cmd = services.send_command(f"unenroll:{imei}", "unenroll", lambda: PayTriggerClient().unenroll([imei]),
                                        imei=imei, body={"imeiInfo": imei}, reason=reason or "Release before activation")
        else:
            cmd = services.send_command(f"remove:{lock_profile.pk}:{imei}", "remove_lock",
                                        lambda: PayTriggerClient().remove_lock(imei=imei, device_tag=lock_profile.provider_device_id or None),
                                        imei=imei, body={"imei": imei}, reason=reason or "Release")
        return self._result(cmd, "released", "release")

    def get_device_status(self, lock_profile):
        from paytrigger import services
        from paytrigger.client import PayTriggerClient

        result = PayTriggerClient().lock_state(imei=lock_profile.imei)
        if not result.ok or not isinstance(result.data, dict):
            return normalised_result(success=False, provider=PROVIDER_NAME, message=result.plain_error,
                                     error=result.plain_error)
        data = {"imei": lock_profile.imei, **result.data}
        device = services.record_device_state(data, "read")
        status = services.lock_status_for(device.server_state, device.mobile_locked)
        return normalised_result(success=True, provider=PROVIDER_NAME, provider_device_id=device.device_tag or None,
                                 status=status, message=f"PayTrigger: {device.state_text}",
                                 raw_response={k: v for k, v in result.data.items() if k in (
                                     "lockState", "serverState", "mobileStatus", "serverLockStatus", "expiration")})
