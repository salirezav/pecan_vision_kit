"""Wi-Fi client join and access point for the admin page.

The web service runs as the kit user. That user has passwordless sudo, so the
admin actions call scripts/wifi-ctl.py through `sudo -n`. The Pi has one Wi-Fi
radio: joining a network turns the access point off, and starting the access
point drops a joined network. Ethernet is left alone.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
AP_CONNECTION = "PecanCam-AP"
AP_ADDRESS = "10.42.0.1"
HELPER = ROOT / "scripts" / "wifi-ctl.py"
CREDENTIALS_PATH = ROOT / "config" / "ap-credentials.txt"

Runner = Callable[[list[str], int], tuple[int, str]]
Invoker = Callable[..., dict[str, Any]]

IDLE_JOB: dict[str, Any] = {"phase": "idle", "ssid": None, "error": None, "kind": None}


def short_hostname(hostname: str | None = None) -> str:
    name = socket.gethostname() if hostname is None else hostname
    host = str(name or "").strip().split(".")[0]
    return host or "pecan"


def default_ap_password(hostname: str | None = None) -> str:
    return f"{short_hostname(hostname)}1234"


def split_terse(line: str) -> list[str]:
    """Split an `nmcli -t` line. Colons and backslashes inside fields are escaped."""
    fields: list[str] = []
    buf: list[str] = []
    escaped = False
    for char in line:
        if escaped:
            buf.append(char)
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if char == ":":
            fields.append("".join(buf))
            buf = []
            continue
        buf.append(char)
    fields.append("".join(buf))
    return fields


def is_open_security(security: str) -> bool:
    return security.strip().lower() in {"", "--", "none", "open"}


def parse_wifi_list(text: str) -> list[dict[str, Any]]:
    best: dict[str, dict[str, Any]] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = split_terse(line)
        if len(parts) < 4:
            continue
        in_use_raw, ssid, signal_raw, *security_parts = parts
        ssid = ssid.strip()
        if not ssid:
            continue
        try:
            signal = int(str(signal_raw).strip())
        except ValueError:
            signal = 0
        security = ":".join(security_parts).strip()
        open_network = is_open_security(security)
        in_use = in_use_raw.strip() == "*"
        current = best.get(ssid)
        if current is None or signal > int(current["signal"]):
            best[ssid] = {
                "ssid": ssid,
                "signal": signal,
                "security": "Open" if open_network else security,
                "open": open_network,
                "in_use": in_use or bool(current and current["in_use"]),
            }
        elif in_use:
            current["in_use"] = True
    rows = list(best.values())
    rows.sort(key=lambda row: (-int(row["signal"]), str(row["ssid"]).casefold()))
    return rows


def parse_devices(text: str) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = split_terse(line)
        if len(parts) < 3:
            continue
        connection = ":".join(parts[3:]) if len(parts) > 3 else ""
        rows.append(
            {
                "device": parts[0],
                "type": parts[1],
                "state": parts[2],
                "connection": connection,
            }
        )
    return rows


def pick_wifi_device(devices: list[dict[str, str]]) -> dict[str, str] | None:
    wifi = [row for row in devices if row.get("type") == "wifi"]
    for row in wifi:
        if row.get("device") == "wlan0":
            return row
    return wifi[0] if wifi else None


def ipv4_host(text: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line:
            return line.split("/")[0]
    return ""


def connected_state(state: str) -> bool:
    return state.strip().lower().startswith("connected")


def connecting_state(state: str) -> bool:
    lowered = state.strip().lower()
    return lowered.startswith("connecting") or "configur" in lowered


def clean_nmcli_error(text: str) -> str:
    lines: list[str] = []
    for line in (text or "").splitlines():
        line = line.strip()
        if line.lower().startswith("error:"):
            line = line.split(":", 1)[1].strip()
        if line:
            lines.append(line)
    return " ".join(lines).strip() or "The Wi-Fi request failed."


def validate_ssid(ssid: str) -> str | None:
    if not ssid:
        return "Enter a network name."
    if any(ord(char) < 32 for char in ssid):
        return "The network name cannot include a line break."
    if len(ssid.encode("utf-8")) > 32:
        return "The network name must be 32 characters or fewer."
    return None


def validate_psk(password: str) -> str | None:
    if any(ord(char) < 32 for char in password):
        return "The password cannot include a line break."
    size = len(password.encode("utf-8"))
    if size < 8 or size > 63:
        return "The password must be 8 to 63 characters."
    return None


def ap_credentials_text(ssid: str, password: str) -> str:
    return f"SSID={ssid}\nPASSWORD={password}\nWEB=http://{AP_ADDRESS}:8080\n"


def write_ap_credentials(path: Path, ssid: str, password: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(ap_credentials_text(ssid, password), encoding="utf-8")
    os.chmod(temp, 0o600)
    os.replace(temp, path)


def _ap_view(raw: dict[str, Any], hostname: str) -> dict[str, Any]:
    default_ssid = short_hostname(hostname)
    default_password = default_ap_password(hostname)
    ap_raw = raw.get("ap") if isinstance(raw.get("ap"), dict) else {}
    saved_ssid = str(ap_raw.get("ssid") or "").strip()
    saved_password = str(ap_raw.get("password") or "").strip()
    if saved_password in {"", "--"}:
        saved_password = default_password
    device_state = str(raw.get("device_state") or "")
    connection = str(raw.get("connection") or "")
    active = bool(ap_raw.get("active")) or (
        connection == AP_CONNECTION and connected_state(device_state)
    )
    enabled = active or bool(ap_raw.get("autoconnect"))
    return {
        "enabled": enabled,
        "active": active,
        "ssid": saved_ssid or default_ssid,
        "password": saved_password,
        "default_ssid": default_ssid,
        "default_password": default_password,
        "address": AP_ADDRESS,
    }


def build_status(raw: dict[str, Any], job: dict[str, Any] | None = None) -> dict[str, Any]:
    job = job or dict(IDLE_JOB)
    hostname = str(raw.get("hostname") or short_hostname())
    ap = _ap_view(raw, hostname)
    if not raw.get("ok", False) and not (
        job.get("phase") == "running" and job.get("kind") == "connect"
    ):
        return {
            "ok": False,
            "error": str(raw.get("error") or "Could not read Wi-Fi status."),
            "hostname": hostname,
            "state": "disconnected",
            "ssid": None,
            "still_connected": None,
            "ip": None,
            "ap": ap,
        }

    device_state = str(raw.get("device_state") or "")
    connection = str(raw.get("connection") or "")
    mode = str(raw.get("mode") or "").strip().lower()
    ip = str(raw.get("ip") or "") or None
    client_connected = (
        connected_state(device_state)
        and mode != "ap"
        and bool(connection)
        and connection != AP_CONNECTION
    )
    failed_attempt = job.get("phase") == "error" and bool(job.get("ssid"))
    still_connected = connection if client_connected and failed_attempt else None

    if job.get("phase") == "running" and job.get("kind") == "connect":
        state = "connecting"
        ssid = job.get("ssid")
        error = None
        shown_ip = None
        still_connected = None
    elif client_connected and not failed_attempt:
        state = "connected"
        ssid = connection
        error = None
        shown_ip = ip
    elif connecting_state(device_state) and not failed_attempt and not ap["active"]:
        state = "connecting"
        ssid = job.get("ssid") or connection or None
        error = None
        shown_ip = None
        still_connected = None
    elif failed_attempt or job.get("phase") == "error":
        state = "failed"
        ssid = job.get("ssid")
        error = str(job.get("error") or "Could not connect.")
        shown_ip = ip if still_connected else None
    else:
        state = "disconnected"
        ssid = None
        error = None
        shown_ip = None
        still_connected = None

    return {
        "ok": True,
        "hostname": hostname,
        "state": state,
        "ssid": ssid,
        "error": error,
        "still_connected": still_connected,
        "ip": shown_ip,
        "ap": ap,
    }


def subprocess_run(args: list[str], timeout: int = 20) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return 1, "The Wi-Fi request timed out."
    except OSError as exc:
        return 1, str(exc)
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if out and err:
        text = f"{out}\n{err}"
    else:
        text = out or err
    return proc.returncode, text


class WifiOps:
    """nmcli operations. Run as root from wifi-ctl.py."""

    def __init__(
        self,
        run: Runner,
        credentials_path: Path = CREDENTIALS_PATH,
        write_credentials: bool = True,
    ) -> None:
        self.run = run
        self.credentials_path = credentials_path
        self.write_credentials = write_credentials

    def snapshot(self) -> dict[str, Any]:
        hostname = short_hostname()
        code, device_text = self.run(
            ["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device"],
            15,
        )
        if code != 0:
            return {"ok": False, "error": clean_nmcli_error(device_text), "hostname": hostname}
        wifi = pick_wifi_device(parse_devices(device_text))
        device_name = wifi["device"] if wifi else ""
        device_state = wifi["state"] if wifi else ""
        connection = wifi["connection"] if wifi else ""
        mode = ""
        if connection:
            mode_code, mode_text = self.run(
                ["nmcli", "-g", "802-11-wireless.mode", "connection", "show", connection],
                15,
            )
            if mode_code == 0:
                mode = mode_text.strip()
        ip = ""
        if device_name:
            ip_code, ip_text = self.run(
                ["nmcli", "-g", "IP4.ADDRESS", "device", "show", device_name],
                15,
            )
            if ip_code == 0:
                ip = ipv4_host(ip_text)
        ap = self._read_ap(connection, device_state)
        return {
            "ok": True,
            "hostname": hostname,
            "wifi_device": device_name,
            "device_state": device_state,
            "connection": connection,
            "mode": mode,
            "ip": ip,
            "ap": ap,
        }

    def _read_ap(self, connection: str, device_state: str) -> dict[str, Any]:
        code, _text = self.run(
            ["nmcli", "-g", "connection.id", "connection", "show", AP_CONNECTION],
            10,
        )
        if code != 0:
            return {
                "exists": False,
                "active": False,
                "autoconnect": False,
                "ssid": "",
                "password": "",
            }
        ssid = self._field("802-11-wireless.ssid")
        password = self._field("802-11-wireless-security.psk", secrets=True)
        autoconnect = self._field("connection.autoconnect").lower() == "yes"
        active = connection == AP_CONNECTION and connected_state(device_state)
        return {
            "exists": True,
            "active": active,
            "autoconnect": autoconnect,
            "ssid": ssid,
            "password": password,
        }

    def _field(self, name: str, secrets: bool = False) -> str:
        args = ["nmcli"]
        if secrets:
            args.append("-s")
        args.extend(["-g", name, "connection", "show", AP_CONNECTION])
        code, text = self.run(args, 10)
        if code != 0:
            return ""
        return text.strip()

    def scan(self) -> dict[str, Any]:
        snap = self.snapshot()
        cmd = [
            "nmcli",
            "-t",
            "-f",
            "IN-USE,SSID,SIGNAL,SECURITY",
            "device",
            "wifi",
            "list",
            "--rescan",
            "yes",
        ]
        device = str(snap.get("wifi_device") or "")
        if device:
            cmd.extend(["ifname", device])
        code, text = self.run(cmd, 40)
        if code != 0:
            return {"ok": False, "error": clean_nmcli_error(text), "networks": []}
        return {"ok": True, "networks": parse_wifi_list(text)}

    def connect(self, ssid: str, password: str) -> dict[str, Any]:
        ssid = ssid.strip()
        password = password.strip()
        error = validate_ssid(ssid)
        if error:
            return {"ok": False, "error": error}
        if password:
            error = validate_psk(password)
            if error:
                return {"ok": False, "error": error}
        snap = self.snapshot()
        if not snap.get("ok"):
            return {"ok": False, "error": snap.get("error") or "Could not read Wi-Fi status."}
        device = str(snap.get("wifi_device") or "")
        if not device:
            return {"ok": False, "error": "No Wi-Fi device found."}
        # One radio. Drop the access point before asking to join a network.
        self.run(
            ["nmcli", "connection", "modify", AP_CONNECTION, "connection.autoconnect", "no"],
            15,
        )
        self.run(["nmcli", "connection", "down", AP_CONNECTION], 20)
        self.run(["rfkill", "unblock", "wifi"], 10)
        self.run(["nmcli", "radio", "wifi", "on"], 15)
        command = ["nmcli", "--wait", "45", "device", "wifi", "connect", ssid, "ifname", device]
        if password:
            command.extend(["password", password])
        code, text = self.run(command, 60)
        if code != 0:
            return {"ok": False, "error": clean_nmcli_error(text)}
        return {"ok": True, "ssid": ssid}

    def apply_ap(self, enabled: bool, ssid: str, password: str) -> dict[str, Any]:
        ssid = ssid.strip() or short_hostname()
        password = password.strip() or default_ap_password()
        error = validate_ssid(ssid) or validate_psk(password)
        if error:
            return {"ok": False, "error": error}
        snap = self.snapshot()
        if not snap.get("ok"):
            return {"ok": False, "error": snap.get("error") or "Could not read Wi-Fi status."}
        device = str(snap.get("wifi_device") or "")
        if not device:
            return {"ok": False, "error": "No Wi-Fi device found."}
        exists = bool((snap.get("ap") or {}).get("exists"))
        if exists:
            code, text = self.run(
                [
                    "nmcli",
                    "connection",
                    "modify",
                    AP_CONNECTION,
                    "802-11-wireless.ssid",
                    ssid,
                    "802-11-wireless.mode",
                    "ap",
                    "802-11-wireless.band",
                    "bg",
                    "ipv4.method",
                    "shared",
                    "wifi-sec.key-mgmt",
                    "wpa-psk",
                    "wifi-sec.psk",
                    password,
                    "connection.autoconnect",
                    "yes" if enabled else "no",
                    "connection.autoconnect-priority",
                    "100",
                ],
                20,
            )
        else:
            code, text = self.run(
                [
                    "nmcli",
                    "connection",
                    "add",
                    "type",
                    "wifi",
                    "ifname",
                    device,
                    "con-name",
                    AP_CONNECTION,
                    "autoconnect",
                    "yes" if enabled else "no",
                    "ssid",
                    ssid,
                    "802-11-wireless.mode",
                    "ap",
                    "802-11-wireless.band",
                    "bg",
                    "ipv4.method",
                    "shared",
                    "wifi-sec.key-mgmt",
                    "wpa-psk",
                    "wifi-sec.psk",
                    password,
                ],
                20,
            )
        if code != 0:
            return {"ok": False, "error": clean_nmcli_error(text)}
        self.run(
            ["nmcli", "connection", "modify", AP_CONNECTION, "connection.autoconnect-priority", "100"],
            15,
        )
        if enabled:
            self.run(["rfkill", "unblock", "wifi"], 10)
            self.run(["nmcli", "radio", "wifi", "on"], 15)
            client = str(snap.get("connection") or "")
            mode = str(snap.get("mode") or "").strip().lower()
            if (
                client
                and client != AP_CONNECTION
                and mode != "ap"
                and connected_state(str(snap.get("device_state") or ""))
            ):
                self.run(["nmcli", "connection", "down", client], 20)
            up_code, up_text = self.run(
                ["nmcli", "connection", "up", AP_CONNECTION, "ifname", device],
                40,
            )
            self._store(ssid, password)
            if up_code != 0:
                return {"ok": False, "error": clean_nmcli_error(up_text)}
        else:
            self.run(["nmcli", "connection", "down", AP_CONNECTION], 20)
            self._store(ssid, password)
        return {"ok": True, "ssid": ssid, "enabled": enabled}

    def _store(self, ssid: str, password: str) -> None:
        if not self.write_credentials:
            return
        try:
            write_ap_credentials(self.credentials_path, ssid, password)
        except OSError:
            return


def sudo_wifi_ctl(command: str, payload: dict[str, Any] | None = None, timeout: int = 20) -> dict[str, Any]:
    """Run the root helper. `sudo -n` works because the kit user needs no password."""
    try:
        proc = subprocess.run(
            ["sudo", "-n", "/usr/bin/python3", str(HELPER), command],
            input=json.dumps(payload) if payload is not None else None,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "The Wi-Fi request timed out."}
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    return _helper_result(proc.returncode, proc.stdout or "", proc.stderr or "")


def _helper_result(code: int, stdout: str, stderr: str) -> dict[str, Any]:
    text = stdout.strip()
    if text:
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict):
            if code != 0 and data.get("ok") is not False:
                data["ok"] = False
                data.setdefault("error", stderr.strip() or "The Wi-Fi request failed.")
            return data
    if code != 0:
        message = stderr.strip() or text or "The Wi-Fi request failed."
        if "password is required" in message.lower():
            message = "Passwordless sudo is required to change Wi-Fi."
        return {"ok": False, "error": message}
    return {"ok": False, "error": "The Wi-Fi helper returned nothing."}


class WifiManager:
    def __init__(self, invoke: Invoker | None = None) -> None:
        self._invoke = invoke or sudo_wifi_ctl
        self._lock = threading.Lock()
        self._job = dict(IDLE_JOB)
        self._busy: str | None = None

    def status(self) -> dict[str, Any]:
        with self._lock:
            job = dict(self._job)
        try:
            raw = self._invoke("status", timeout=15)
        except Exception as exc:  # noqa: BLE001
            raw = {"ok": False, "error": str(exc)}
        if not isinstance(raw, dict):
            raw = {"ok": False, "error": "Unexpected Wi-Fi status."}
        return build_status(raw, job)

    def scan(self) -> dict[str, Any]:
        try:
            result = self._invoke("scan", timeout=45)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc), "networks": []}
        if not isinstance(result, dict):
            return {"ok": False, "error": "Unexpected scan result.", "networks": []}
        return result

    def start_connect(self, ssid: str, password: str) -> dict[str, Any]:
        ssid = ssid.strip()
        password = password.strip()
        error = validate_ssid(ssid)
        if error:
            return {"ok": False, "error": error}
        if password:
            error = validate_psk(password)
            if error:
                return {"ok": False, "error": error}
        with self._lock:
            if self._busy:
                if self._job.get("phase") == "running" and self._job.get("kind") == "connect":
                    return {"ok": True, "state": "connecting", "ssid": self._job.get("ssid")}
                return {"ok": False, "busy": True, "error": "Wi-Fi is already being changed."}
            self._busy = "connect"
            self._job = {"phase": "running", "ssid": ssid, "error": None, "kind": "connect"}
        thread = threading.Thread(
            target=self._connect_worker,
            args=(ssid, password),
            daemon=True,
        )
        thread.start()
        return {"ok": True, "state": "connecting", "ssid": ssid}

    def _connect_worker(self, ssid: str, password: str) -> None:
        try:
            result = self._invoke(
                "connect",
                {"ssid": ssid, "password": password},
                timeout=70,
            )
            if not isinstance(result, dict):
                result = {"ok": False, "error": "Unexpected connection result."}
            if result.get("ok"):
                job = {"phase": "done", "ssid": ssid, "error": None, "kind": "connect"}
            else:
                job = {
                    "phase": "error",
                    "ssid": ssid,
                    "error": str(result.get("error") or "Could not connect."),
                    "kind": "connect",
                }
        except Exception as exc:  # noqa: BLE001
            job = {"phase": "error", "ssid": ssid, "error": str(exc), "kind": "connect"}
        with self._lock:
            self._job = job
            self._busy = None

    def apply_ap(self, enabled: bool, ssid: str, password: str) -> dict[str, Any]:
        if not isinstance(enabled, bool):
            return {"ok": False, "error": "Choose whether the access point is enabled."}
        resolved_ssid = ssid.strip() or short_hostname()
        resolved_password = password.strip() or default_ap_password()
        error = validate_ssid(resolved_ssid) or validate_psk(resolved_password)
        if error:
            return {"ok": False, "error": error}
        with self._lock:
            if self._busy:
                return {"ok": False, "busy": True, "error": "Wi-Fi is already being changed."}
            self._busy = "ap"
        try:
            result = self._invoke(
                "ap",
                {"enabled": enabled, "ssid": resolved_ssid, "password": resolved_password},
                timeout=50,
            )
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "error": str(exc)}
        finally:
            with self._lock:
                if isinstance(result, dict) and result.get("ok"):
                    self._job = dict(IDLE_JOB)
                self._busy = None
        if not isinstance(result, dict):
            return {"ok": False, "error": "Unexpected access point result."}
        return result


manager = WifiManager()
