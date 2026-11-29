#!/usr/bin/python3
"""Root helper for the admin Wi-Fi controls.

The kit user runs this with `sudo -n`. It only scans, joins a network, or
changes the PecanCam-AP access point. It does not take a free-form nmcli
command, and it does not change Ethernet.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP))

from wifi import WifiOps, subprocess_run  # noqa: E402


def read_payload() -> dict:
    raw = sys.stdin.read(8192)
    extra = sys.stdin.read(1)
    if extra:
        raise ValueError("Wi-Fi request is too large.")
    if not raw.strip():
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object.")
    return data


def main() -> int:
    if len(sys.argv) != 2:
        result = {"ok": False, "error": "Missing command."}
    else:
        result = dispatch(sys.argv[1])
    json.dump(result, sys.stdout)
    sys.stdout.write("\n")
    return 0 if result.get("ok") else 1


def dispatch(command: str) -> dict:
    ops = WifiOps(subprocess_run)
    try:
        if command == "status":
            return ops.snapshot()
        if command == "scan":
            return ops.scan()
        if command == "connect":
            payload = read_payload()
            return ops.connect(str(payload.get("ssid") or ""), str(payload.get("password") or ""))
        if command == "ap":
            payload = read_payload()
            enabled = payload.get("enabled")
            if not isinstance(enabled, bool):
                return {"ok": False, "error": "Choose whether the access point is enabled."}
            return ops.apply_ap(enabled, str(payload.get("ssid") or ""), str(payload.get("password") or ""))
        return {"ok": False, "error": "Unknown Wi-Fi command."}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


if __name__ == "__main__":
    sys.exit(main())
