"""Loopback-only direct HTTP opener for the T42 target example.

On macOS, Python's ``urllib`` applies the system HTTP proxy to
``http://127.0.0.1:...`` requests, so plain ``urlopen`` calls to the local
target server can be intercepted by an ambient proxy. T42 target tools/tests
therefore use a direct opener (``ProxyHandler({})``) **for loopback URLs
only**; external URLs keep the default, proxy-aware opener.
"""

from __future__ import annotations

from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener, urlopen

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

#: Built once; ``ProxyHandler({})`` explicitly disables all proxy detection
#: (environment variables and platform/system proxy settings) for this opener.
_DIRECT_OPENER = build_opener(ProxyHandler({}))


def is_loopback_url(url: str) -> bool:
    """Return whether ``url`` targets a loopback host."""

    hostname = (urlsplit(url).hostname or "").lower()
    if hostname in LOOPBACK_HOSTS:
        return True
    # 127.0.0.0/8 is loopback; treat valid dotted-quad 127.x.y.z as local too.
    parts = hostname.split(".")
    if len(parts) != 4 or parts[0] != "127":
        return False
    try:
        return all(0 <= int(part) <= 255 for part in parts)
    except ValueError:
        return False


def open_url(request: Request, *, timeout: float):
    """Open ``request`` directly for loopback, default (proxy-aware) otherwise."""

    if is_loopback_url(request.full_url):
        return _DIRECT_OPENER.open(request, timeout=timeout)
    return urlopen(request, timeout=timeout)
