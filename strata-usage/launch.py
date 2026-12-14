"""Strata Live launcher - what the run bat calls.

Makes sure the usage dashboard server is running (starts it headless when it is not), then opens
the Strata Live floating panel, so the panel appears together with Strata.  The usage server owns
the rest: when the panel is closed with its x button, the server opens the dashboard in the default
browser - but only when no dashboard tab is open (a tab pings /api/heartbeat every 5 s), so a webui
that is already open never gets a second copy.

  py -3 webui\\launch.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

WEBUI_DIR = Path(__file__).resolve().parent
PORTS = range(8737, 8757)          # the server binds 8737 and scans up to +20, exactly like here


def _ping(port: int):
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/ping" % port, timeout=1) as r:
            j = json.loads(r.read().decode("utf-8"))
        return port if j.get("app") == "strata-usage-ui" else None
    except Exception:                                        # noqa: BLE001
        return None


def _find_server():
    return next((p for p in PORTS if _ping(p)), None)


def main() -> int:
    port = _find_server()
    if port is None:
        kwargs = {"creationflags": 0x08000000} if os.name == "nt" else {}
        subprocess.Popen([sys.executable, str(WEBUI_DIR / "server.py"), "--no-browser"],
                         cwd=str(WEBUI_DIR), **kwargs)
        for _ in range(40):                                  # wait up to ~20 s for the bind
            time.sleep(0.5)
            port = _find_server()
            if port:
                break
        if port is None:
            print("Strata Live: the usage server did not come up - panel not opened")
            return 1
    req = urllib.request.Request("http://127.0.0.1:%d/api/overlay" % port,
                                 data=json.dumps({"action": "show"}).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            j = json.loads(r.read().decode("utf-8"))
    except Exception as e:                                    # noqa: BLE001
        print("Strata Live: could not open the panel (%s)" % e)
        return 1
    if j.get("running"):
        print("Strata Live: floating panel open - dashboard at http://127.0.0.1:%d/" % port)
        return 0
    print("Strata Live: the panel did not open")
    return 1


if __name__ == "__main__":
    sys.exit(main())
