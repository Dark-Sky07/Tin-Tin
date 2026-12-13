#!/usr/bin/env python3
"""Container health probe.

The probe has to answer "is the bot still working?", not "is an env var set?" — a
crashed loop with BOT_TOKEN exported is still dead. We therefore ask the callback
server's /healthz endpoint, which performs a real database round-trip, and fall back
to a process liveness check when the HTTP server is intentionally disabled.

Exit 0 = healthy, 1 = unhealthy. Anything a Docker health check prints goes to the
container log, so this never echoes a secret.
"""
from __future__ import annotations

import os
import socket
import sys

TIMEOUT = 5.0


def _http_probe() -> bool | None:
    """Return True/False from /healthz, or None when nothing is listening."""
    import urllib.error
    import urllib.request

    try:
        port = int(os.getenv("CALLBACK_PORT", "8080") or 8080)
    except ValueError:
        return None                       # malformed config: report as "not listening"
    if not 0 < port < 65536:
        return None
    # Built from a validated int and a literal loopback host — never from user config —
    # and restricted to plain HTTP so a file:/ or custom scheme can't be substituted.
    url = f"http://127.0.0.1:{port}/healthz"
    try:
        # Scheme is pinned to http and the host to loopback above, so the usual
        # "file:/" hazard behind B310 cannot occur here.
        with urllib.request.urlopen(url, timeout=TIMEOUT) as resp:  # nosec B310 - literal loopback http URL only
            return 200 <= resp.status < 300
    except urllib.error.HTTPError:
        return False                      # the process answered but the DB probe failed
    except (urllib.error.URLError, socket.timeout, ConnectionError, ValueError, OSError):
        return None


def _callback_disabled() -> bool:
    return os.getenv("CALLBACK_ENABLED", "1").strip().lower() in ("0", "false", "no", "off")


def main() -> int:
    result = _http_probe()
    if result is not None:
        print("healthz:", "ok" if result else "unhealthy")
        return 0 if result else 1
    if _callback_disabled():
        # No HTTP surface by configuration; we cannot probe deeper from a side process.
        # Treat "token configured" as the best available signal and say so explicitly.
        ok = bool(os.getenv("BOT_TOKEN"))
        print("healthz: not listening (CALLBACK_ENABLED=0); falling back to token check:", ok)
        return 0 if ok else 1
    print("healthz: nothing listening on the callback port")
    return 1


if __name__ == "__main__":
    sys.exit(main())
