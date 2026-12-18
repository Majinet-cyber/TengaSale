"""Test-wide isolation: no test may reach the internet.

Only loopback (local PostgreSQL in CI) and Unix sockets are allowed. Anything
else fails the same way an offline device would, so code paths must handle it
and no real provider (payments, KYC, SMS, Upya, IMEI) is ever called.
"""

import socket

import pytest

_real_connect = socket.socket.connect
_LOOPBACK = {"127.0.0.1", "::1", "localhost", "0.0.0.0"}


def _guarded_connect(self, address):
    host = address[0] if isinstance(address, tuple) else None
    if host is None or host in _LOOPBACK or str(host).startswith("127."):
        return _real_connect(self, address)
    raise OSError(f"Network access is disabled in tests (attempted {host})")


@pytest.fixture(autouse=True, scope="session")
def _block_network():
    import os

    # A loopback HTTP proxy would otherwise tunnel requests out; drop proxy settings.
    saved = {k: os.environ.pop(k) for k in list(os.environ) if k.lower() in ("http_proxy", "https_proxy", "all_proxy")}
    socket.socket.connect = _guarded_connect
    yield
    socket.socket.connect = _real_connect
    os.environ.update(saved)


@pytest.fixture(autouse=True)
def _fresh_cache():
    """Each test starts with an empty cache, so sign-in failure counters,
    rate limits and catalogue snapshots never leak from one test to another."""
    from django.core.cache import cache

    cache.clear()
    yield
