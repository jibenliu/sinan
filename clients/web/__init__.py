"""Sinan (formerly AgentConsistency) browser client and API proxy.

``create_web_server`` is loaded lazily so ``python -m clients.web.server`` does
not import the server module twice (which emits a runpy RuntimeWarning).
"""

__all__ = ["create_web_server"]


def __getattr__(name: str):
    if name == "create_web_server":
        from clients.web.server import create_web_server

        return create_web_server
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
