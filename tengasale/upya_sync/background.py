"""Keeps the Upya copy current inside the always-on web process, so no paid worker is needed.

Started once from config/wsgi.py. Every tick is safe to repeat and safe to run
in two processes at once: runs are claimed in the database and writes are upserts.
"""
import logging
import os
import threading
import time

from django.db import close_old_connections, connection

logger = logging.getLogger(__name__)
TICK_SECONDS = 60
_started = threading.Event()


def tick() -> None:
    from .outbox import send_if_due
    from .services import refresh_if_due

    refresh_if_due()
    send_if_due()  # does nothing unless sending was switched on
    from paytrigger.services import sync_repayments

    sync_repayments()  # does nothing unless PayTrigger repayment sync was switched on; never sends twice


def _loop() -> None:
    time.sleep(20)  # let the first requests through
    while True:
        close_old_connections()
        try:
            tick()
        except Exception:
            logger.exception("upya_background_tick_failed")
        finally:
            connection.close()
        time.sleep(TICK_SECONDS)


def start() -> bool:
    """Only on the server (Render sets RENDER), and only once per process."""
    if _started.is_set() or not os.environ.get("RENDER") or os.environ.get("UPYA_BACKGROUND_SYNC", "").lower() == "false":
        return False
    _started.set()
    threading.Thread(target=_loop, name="upya-background", daemon=True).start()
    return True
