"""Wi-Fi list parsing, connection state, and nmcli command shape."""

from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

from wifi import (  # noqa: E402
    AP_CONNECTION,
    WifiManager,
    WifiOps,
    build_status,
    default_ap_password,
    parse_devices,
    parse_wifi_list,
    pick_wifi_device,
    short_hostname,
    split_terse,
    validate_psk,
    validate_ssid,
)


def plant_wifi(text: str = "wlan0:wifi:connected:PlantNet") -> dict:
    def run(args: list[str], timeout: int = 20) -> tuple[int, str]:
        del timeout
        if args[1:3] == ["-t", "-f"]:
            return 0, text
        if args[1:3] == ["-g", "802-11-wireless.mode"]:
            return 0, "infrastructure"
        if args[1:3] == ["-g", "IP4.ADDRESS"]:
            return 0, "192.168.86.125/24"
        if args[1:3] == ["-g", "connection.id"]:
            return 1, "not found"
        return 0, ""

    return run


class ParseTests(unittest.TestCase):
    def test_terse_unescapes_colon_and_backslash(self) -> None:
        self.assertEqual(split_terse(r"*:My\:Net:80:WPA2"), ["*", "My:Net", "80", "WPA2"])
        self.assertEqual(split_terse(r" :Cafe\\Bar:40:--"), [" ", r"Cafe\Bar", "40", "--"])

    def test_scan_keeps_strongest_and_marks_in_use(self) -> None:
        text = "\n".join(
            [
                " :Niloofar Khanoom:100:WPA2",
                "*:Niloofar Khanoom:76:WPA2",
                " :Niloofar Khanoom:47:WPA2",
                " :Cafe:60:--",
                " : :20:WPA2",
            ]
        )
        rows = parse_wifi_list(text)
        self.assertEqual([row["ssid"] for row in rows], ["Niloofar Khanoom", "Cafe"])
        self.assertEqual(rows[0]["signal"], 100)
        self.assertTrue(rows[0]["in_use"])
        self.assertFalse(rows[0]["open"])
        self.assertTrue(rows[1]["open"])
        self.assertEqual(rows[1]["security"], "Open")

    def test_pick_wifi_ignores_ethernet_and_p2p(self) -> None:
        devices = parse_devices(
            "\n".join(
                [
                    "eth0:ethernet:connected:Wired connection 1",
                    "p2p-dev-wlan0:wifi-p2p:disconnected:",
                    "wlan0:wifi:disconnected:",
                ]
            )
        )
        picked = pick_wifi_device(devices)
        self.assertIsNotNone(picked)
        assert picked is not None
        self.assertEqual(picked["device"], "wlan0")

    def test_default_password_uses_short_hostname(self) -> None:
        self.assertEqual(short_hostname("usda-vision-01.local"), "usda-vision-01")
        self.assertEqual(default_ap_password("usda-vision-01.local"), "usda-vision-011234")

    def test_password_length(self) -> None:
        self.assertIsNone(validate_psk("usda-vision-011234"))
        self.assertIsNotNone(validate_psk("short"))
        self.assertIsNotNone(validate_ssid(""))


class StatusTests(unittest.TestCase):
    def test_connected_client(self) -> None:
        status = build_status(
            {
                "ok": True,
                "hostname": "usda-vision-01",
                "device_state": "connected",
                "connection": "PlantNet",
                "mode": "infrastructure",
                "ip": "192.168.86.125",
                "ap": {"exists": False, "active": False, "autoconnect": False, "ssid": "", "password": ""},
            },
            {"phase": "idle"},
        )
        self.assertEqual(status["state"], "connected")
        self.assertEqual(status["ssid"], "PlantNet")
        self.assertEqual(status["ip"], "192.168.86.125")
        self.assertEqual(status["ap"]["ssid"], "usda-vision-01")
        self.assertEqual(status["ap"]["password"], "usda-vision-011234")
        self.assertFalse(status["ap"]["enabled"])

    def test_access_point_is_not_a_joined_network(self) -> None:
        status = build_status(
            {
                "ok": True,
                "hostname": "usda-vision-01",
                "device_state": "connected",
                "connection": AP_CONNECTION,
                "mode": "ap",
                "ip": "10.42.0.1",
                "ap": {
                    "exists": True,
                    "active": True,
                    "autoconnect": True,
                    "ssid": "usda-vision-01",
                    "password": "usda-vision-011234",
                },
            },
            {"phase": "idle"},
        )
        self.assertEqual(status["state"], "disconnected")
        self.assertTrue(status["ap"]["active"])
        self.assertIsNone(status["ip"])

    def test_trying_then_failure_keeps_the_error(self) -> None:
        raw = {
            "ok": True,
            "hostname": "usda-vision-01",
            "device_state": "disconnected",
            "connection": "",
            "mode": "",
            "ip": "",
            "ap": {},
        }
        trying = build_status(raw, {"phase": "running", "kind": "connect", "ssid": "Cafe", "error": None})
        self.assertEqual(trying["state"], "connecting")
        self.assertEqual(trying["ssid"], "Cafe")
        failed = build_status(
            raw,
            {"phase": "error", "kind": "connect", "ssid": "Cafe", "error": "Secrets were required, but not provided."},
        )
        self.assertEqual(failed["state"], "failed")
        self.assertIn("Secrets", failed["error"])

    def test_failed_attempt_reports_the_network_that_is_still_up(self) -> None:
        status = build_status(
            {
                "ok": True,
                "hostname": "usda-vision-01",
                "device_state": "connected",
                "connection": "PlantNet",
                "mode": "infrastructure",
                "ip": "192.168.86.125",
                "ap": {},
            },
            {"phase": "error", "kind": "connect", "ssid": "Cafe", "error": "No network with SSID 'Cafe' found."},
        )
        self.assertEqual(status["state"], "failed")
        self.assertEqual(status["ssid"], "Cafe")
        self.assertEqual(status["still_connected"], "PlantNet")

    def test_failed_attempt_stays_visible_when_already_on_that_network(self) -> None:
        status = build_status(
            {
                "ok": True,
                "hostname": "usda-vision-01",
                "device_state": "connected",
                "connection": "PlantNet",
                "mode": "infrastructure",
                "ip": "192.168.86.125",
                "ap": {},
            },
            {"phase": "error", "kind": "connect", "ssid": "PlantNet", "error": "The password was rejected."},
        )
        self.assertEqual(status["state"], "failed")
        self.assertEqual(status["error"], "The password was rejected.")
        self.assertEqual(status["still_connected"], "PlantNet")

    def test_not_connected(self) -> None:
        status = build_status(
            {
                "ok": True,
                "hostname": "usda-vision-01",
                "device_state": "disconnected",
                "connection": "",
                "mode": "",
                "ip": "",
                "ap": {},
            },
            {"phase": "idle"},
        )
        self.assertEqual(status["state"], "disconnected")
        self.assertIsNone(status["ssid"])


class CommandTests(unittest.TestCase):
    def test_connect_drops_access_point_and_passes_password_as_an_argument(self) -> None:
        calls: list[list[str]] = []

        def run(args: list[str], timeout: int = 20) -> tuple[int, str]:
            del timeout
            calls.append(args)
            return plant_wifi()(args)

        ops = WifiOps(run, write_credentials=False)
        result = ops.connect("PlantNet", "correct horse")
        self.assertTrue(result["ok"])
        self.assertIn(
            ["nmcli", "connection", "down", AP_CONNECTION],
            calls,
        )
        connect = [cmd for cmd in calls if "wifi" in cmd and "connect" in cmd][-1]
        self.assertEqual(
            connect,
            [
                "nmcli",
                "--wait",
                "45",
                "device",
                "wifi",
                "connect",
                "PlantNet",
                "ifname",
                "wlan0",
                "password",
                "correct horse",
            ],
        )
        self.assertNotIn("eth0", [part for cmd in calls for part in cmd])

    def test_open_network_omits_password(self) -> None:
        calls: list[list[str]] = []

        def run(args: list[str], timeout: int = 20) -> tuple[int, str]:
            del timeout
            calls.append(args)
            return plant_wifi("wlan0:wifi:disconnected:")(args)

        result = WifiOps(run, write_credentials=False).connect("Cafe", "")
        self.assertTrue(result["ok"])
        connect = [cmd for cmd in calls if cmd[1:4] == ["--wait", "45", "device"]][-1]
        self.assertNotIn("password", connect)

    def test_enable_access_point_creates_it_and_drops_the_joined_network(self) -> None:
        calls: list[list[str]] = []
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ap-credentials.txt"

            def run(args: list[str], timeout: int = 20) -> tuple[int, str]:
                del timeout
                calls.append(args)
                return plant_wifi()(args)

            result = WifiOps(run, credentials_path=path).apply_ap(
                True,
                "usda-vision-01",
                "usda-vision-011234",
            )
            self.assertTrue(result["ok"], result)
            self.assertIn("usda-vision-01", path.read_text())
            self.assertIn("usda-vision-011234", path.read_text())
            self.assertTrue(any(cmd[1:3] == ["connection", "add"] and "usda-vision-01" in cmd for cmd in calls))
            self.assertIn(["nmcli", "connection", "down", "PlantNet"], calls)
            self.assertIn(["nmcli", "connection", "up", AP_CONNECTION, "ifname", "wlan0"], calls)
            self.assertFalse(any("Wired connection 1" in cmd for cmd in calls))

    def test_disable_access_point_does_not_bring_it_up(self) -> None:
        calls: list[list[str]] = []

        def run(args: list[str], timeout: int = 20) -> tuple[int, str]:
            del timeout
            calls.append(args)
            if args[1:3] == ["-t", "-f"]:
                return 0, f"wlan0:wifi:connected:{AP_CONNECTION}"
            if args[1:3] == ["-g", "802-11-wireless.mode"]:
                return 0, "ap"
            if args[1:3] == ["-g", "IP4.ADDRESS"]:
                return 0, "10.42.0.1/24"
            if args[1:3] == ["-g", "connection.id"]:
                return 0, AP_CONNECTION
            if args[1:3] == ["-g", "802-11-wireless.ssid"]:
                return 0, "usda-vision-01"
            if args[1:4] == ["-s", "-g", "802-11-wireless-security.psk"]:
                return 0, "usda-vision-011234"
            if args[1:3] == ["-g", "connection.autoconnect"]:
                return 0, "yes"
            return 0, ""

        result = WifiOps(run, write_credentials=False).apply_ap(
            False,
            "usda-vision-01",
            "usda-vision-011234",
        )
        self.assertTrue(result["ok"], result)
        modify = [cmd for cmd in calls if cmd[1:3] == ["connection", "modify"] and "connection.autoconnect" in cmd][0]
        self.assertIn("no", modify)
        self.assertIn(["nmcli", "connection", "down", AP_CONNECTION], calls)
        self.assertFalse(any(cmd[1:3] == ["connection", "up"] for cmd in calls))


class ManagerTests(unittest.TestCase):
    def _snapshot(self, state: str = "disconnected", connection: str = "") -> dict:
        return {
            "ok": True,
            "hostname": "usda-vision-01",
            "wifi_device": "wlan0",
            "device_state": state,
            "connection": connection,
            "mode": "infrastructure" if connection else "",
            "ip": "192.168.86.125" if connection else "",
            "ap": {"exists": False, "active": False, "autoconnect": False, "ssid": "", "password": ""},
        }

    def test_connect_shows_trying_then_the_error(self) -> None:
        started = threading.Event()
        release = threading.Event()

        def invoke(command: str, payload: dict | None = None, timeout: int = 20) -> dict:
            del payload, timeout
            if command == "status":
                return self._snapshot()
            if command == "connect":
                started.set()
                release.wait(2)
                return {"ok": False, "error": "Secrets were required, but not provided."}
            return {"ok": False, "error": "unexpected"}

        manager = WifiManager(invoke)
        result = manager.start_connect("Cafe", "password1")
        self.assertEqual(result["state"], "connecting")
        self.assertTrue(started.wait(1))
        self.assertEqual(manager.status()["state"], "connecting")
        release.set()
        status = manager.status()
        for _ in range(50):
            status = manager.status()
            if status["state"] == "failed":
                break
            time.sleep(0.02)
        self.assertEqual(status["state"], "failed")
        self.assertIn("Secrets", status["error"])

    def test_short_password_is_rejected_before_sudo(self) -> None:
        def invoke(command: str, payload: dict | None = None, timeout: int = 20) -> dict:
            del command, payload, timeout
            raise AssertionError("helper should not run")

        manager = WifiManager(invoke)
        result = manager.start_connect("Cafe", "short")
        self.assertFalse(result["ok"])
        ap = manager.apply_ap(True, "usda-vision-01", "short")
        self.assertFalse(ap["ok"])


if __name__ == "__main__":
    unittest.main()
