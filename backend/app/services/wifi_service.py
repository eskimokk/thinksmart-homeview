from __future__ import annotations

from pathlib import Path
import asyncio
import logging
import platform
import re
import uuid
from typing import Any, Awaitable, Callable

from app.utils.process import get_local_ip as _default_local_ip

logger = logging.getLogger("thinksmart.wifi")
WIFI_CONNECT_LOCK_FILE = Path("/tmp/thinksmart-wifi-connect.lock")

RunCmdFn = Callable[..., Awaitable[tuple[int, str, str]]]


async def default_run_cmd(*args: str, timeout: float = 10.0) -> tuple[int, str, str]:
    """Run an external command without blocking the asyncio event loop."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        return -1, "", str(exc)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        await proc.wait()
        if isinstance(exc, asyncio.CancelledError):
            raise
        return -1, "", "command timed out"
    return proc.returncode or 0, out.decode("utf-8", errors="ignore"), err.decode("utf-8", errors="ignore")


def split_nmcli_terse(line: str) -> list[str]:
    """Split an `nmcli -t` line on unescaped `:` and unescape `\\:` / `\\\\`."""
    fields: list[str] = []
    buf: list[str] = []
    escaped = False
    for ch in line:
        if escaped:
            buf.append(ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == ":":
            fields.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    if escaped:
        buf.append("\\")
    fields.append("".join(buf))
    return fields


class WifiService:
    """Manages NetworkManager Wi-Fi scanning, connection transactions, and system-wide persistence."""

    def __init__(
        self,
        *,
        is_linux: Callable[[], bool] | None = None,
        run_cmd: RunCmdFn | None = None,
        get_local_ip: Callable[[], str] | None = None,
    ) -> None:
        self._is_linux = is_linux or (lambda: platform.system() == "Linux")
        self._run_cmd = run_cmd or default_run_cmd
        self._get_local_ip = get_local_ip or _default_local_ip
        self._wifi_lock = asyncio.Lock()

    @staticmethod
    def parse_wifi_list(stdout: str) -> list[dict[str, Any]]:
        by_ssid: dict[str, dict[str, Any]] = {}
        for line in stdout.splitlines():
            parts = split_nmcli_terse(line)
            if len(parts) < 3:
                continue
            in_use = parts[0].strip() == "*"
            ssid = parts[1]
            if not ssid:
                continue
            signal = int(parts[2]) if parts[2].isdigit() else 0
            security = parts[3].strip() if len(parts) >= 4 else ""
            if security == "--":
                security = ""
            freq_raw = parts[4].strip() if len(parts) >= 5 else ""
            m_freq = re.search(r"(\d+)", freq_raw)
            freq_mhz = int(m_freq.group(1)) if m_freq else 0
            band = "5 GHz" if freq_mhz >= 4900 else ("2.4 GHz" if 2000 <= freq_mhz < 4900 else "")
            entry = {
                "in_use": in_use,
                "ssid": ssid,
                "signal": signal,
                "security": security,
                "open": not security,
                "band": band,
                "freq_mhz": freq_mhz,
            }
            prev = by_ssid.get(ssid)
            if prev is None:
                by_ssid[ssid] = entry
            elif in_use and not prev["in_use"]:
                by_ssid[ssid] = entry
            elif in_use == prev["in_use"] and (signal, freq_mhz >= 4900) > (prev["signal"], prev["freq_mhz"] >= 4900):
                by_ssid[ssid] = entry
        return sorted(by_ssid.values(), key=lambda x: (not x["in_use"], -x["signal"], x["ssid"]))

    async def list_wifi_async(self, rescan: bool = False) -> list[dict[str, Any]]:
        if not self._is_linux():
            return [
                {"ssid": "Home-5G (Mock)", "signal": 92, "in_use": True, "security": "WPA2", "open": False, "band": "5 GHz", "freq_mhz": 5200},
                {"ssid": "Studio-WiFi (Mock)", "signal": 68, "in_use": False, "security": "WPA2 WPA3", "open": False, "band": "5 GHz", "freq_mhz": 5745},
                {"ssid": "Cafe-Open (Mock)", "signal": 54, "in_use": False, "security": "", "open": True, "band": "2.4 GHz", "freq_mhz": 2437},
            ]

        mode = "no" if self._wifi_lock.locked() else ("yes" if rescan else "auto")
        rc, stdout, stderr = await self._run_cmd(
            "nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY,FREQ",
            "dev", "wifi", "list", "--rescan", mode,
            timeout=15.0,
        )
        if rc != 0 and mode != "no":
            rc, stdout, stderr = await self._run_cmd(
                "nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY,FREQ",
                "dev", "wifi", "list", "--rescan", "no",
                timeout=10.0,
            )
        if rc != 0:
            logger.warning("nmcli list failed: %s", stderr.strip())
            raise RuntimeError(stderr.strip() or "Wi-Fi 扫描失败")

        networks = self.parse_wifi_list(stdout)
        if mode == "auto" and len(networks) <= 1:
            rc2, stdout2, _ = await self._run_cmd(
                "nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY,FREQ",
                "dev", "wifi", "list", "--rescan", "yes",
                timeout=15.0,
            )
            if rc2 == 0 and stdout2.strip():
                rescanned = self.parse_wifi_list(stdout2)
                if len(rescanned) >= len(networks):
                    networks = rescanned
        return networks

    async def _saved_wifi_profiles(self) -> list[tuple[str, str, bool]]:
        """Return the actual SSID, UUID and active state of saved Wi-Fi profiles."""
        rc, stdout, _ = await self._run_cmd("nmcli", "-t", "-f", "UUID,TYPE,DEVICE", "con", "show", timeout=5.0)
        if rc != 0:
            return []
        profiles: list[tuple[str, str, bool]] = []
        for line in stdout.splitlines():
            parts = split_nmcli_terse(line)
            if len(parts) < 3 or parts[1] not in ("802-11-wireless", "wifi"):
                continue
            profile_id = parts[0]
            rc, value, _ = await self._run_cmd(
                "nmcli", "-e", "no", "-g", "802-11-wireless.ssid", "con", "show", "uuid", profile_id, timeout=5.0
            )
            if rc == 0:
                profiles.append((value.removesuffix("\n"), profile_id, parts[2] == "wlan0"))
        return profiles

    async def _active_wifi_uuid(self) -> str | None:
        rc, stdout, _ = await self._run_cmd("nmcli", "-t", "-f", "UUID,DEVICE", "con", "show", "--active", timeout=5.0)
        if rc == 0:
            for line in stdout.splitlines():
                parts = split_nmcli_terse(line)
                if len(parts) >= 2 and parts[1] == "wlan0" and parts[0]:
                    return parts[0]
        return None

    async def _persist_wifi_profile(self, profile_id: str, has_password: bool) -> str | None:
        args = ["nmcli", "con", "mod", "uuid", profile_id, "connection.permissions", "", "connection.autoconnect", "yes"]
        if has_password:
            args += ["802-11-wireless-security.psk-flags", "0"]
        rc, _, stderr = await self._run_cmd(*args, timeout=5.0)
        if rc != 0:
            return stderr.strip() or "自动重连配置保存失败"
        if not has_password:
            rc, flags, _ = await self._run_cmd(
                "nmcli", "-g", "802-11-wireless-security.psk-flags", "con", "show", "uuid", profile_id, timeout=5.0
            )
            if rc == 0 and re.match(r"[1-9]", flags.strip()):
                return "已保存的密码依赖外部密码管理器，请重新输入密码以便重启后自动连接"
        return None

    async def connect_wifi_async(self, ssid: str, password: str = "", hidden: bool = False) -> dict[str, Any]:
        if not ssid:
            return {"ok": False, "ssid": "", "ip": self._get_local_ip(), "stderr": "Wi-Fi 名称不能为空"}
        if not self._is_linux():
            return {"ok": True, "ssid": ssid, "ip": self._get_local_ip(), "note": "mock on non-Linux host"}

        async with self._wifi_lock:
            task = asyncio.create_task(self._connect_wifi(ssid, password, hidden))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise

    async def _connect_wifi(self, ssid: str, password: str, hidden: bool) -> dict[str, Any]:
        # Signal wifi-watchdog.sh (via tmpfs lock file) not to interfere during a UI switch.
        try:
            WIFI_CONNECT_LOCK_FILE.write_text(f"{ssid}\n", encoding="utf-8")
        except OSError:
            pass
        try:
            return await self._connect_wifi_impl(ssid, password, hidden)
        finally:
            try:
                WIFI_CONNECT_LOCK_FILE.unlink(missing_ok=True)
            except OSError:
                pass

    async def _connect_wifi_impl(self, ssid: str, password: str, hidden: bool) -> dict[str, Any]:
        profiles = await self._saved_wifi_profiles()
        previous_uuid = await self._active_wifi_uuid()
        existing = [profile_id for name, profile_id, _ in profiles if name == ssid]
        candidate_name = None
        if not password and existing:
            target_uuid = previous_uuid if previous_uuid in existing else existing[0]
            rc, stdout, stderr = await self._run_cmd(
                "nmcli", "--wait", "25", "con", "up", "uuid", target_uuid, "ifname", "wlan0", timeout=30.0
            )
        else:
            cmd = ["nmcli", "--wait", "25", "dev", "wifi", "connect", ssid, "ifname", "wlan0"]
            if password:
                candidate_name = f"{ssid} (ThinkSmart {uuid.uuid4().hex[:8]})"
                cmd += ["password", password, "name", candidate_name]
            if hidden:
                cmd += ["hidden", "yes"]
            if candidate_name and previous_uuid in existing:
                rc, stdout, stderr = await self._run_cmd(
                    "nmcli", "con", "clone", "uuid", previous_uuid, candidate_name, timeout=5.0
                )
                if rc == 0:
                    rc, stdout, stderr = await self._run_cmd(
                        "nmcli", "con", "mod", "id", candidate_name,
                        "802-11-wireless-security.psk", password, "802-11-wireless-security.psk-flags", "0",
                        "connection.permissions", "", "connection.autoconnect", "no", timeout=5.0,
                    )
                if rc == 0:
                    rc, stdout, stderr = await self._run_cmd(
                        "nmcli", "--wait", "25", "con", "up", "id", candidate_name, "ifname", "wlan0", timeout=30.0
                    )
            else:
                rc, stdout, stderr = await self._run_cmd(*cmd, timeout=30.0)

        warning = None
        if rc != 0:
            if candidate_name:
                await self._run_cmd("nmcli", "con", "delete", "id", candidate_name, timeout=5.0)
            if previous_uuid and await self._active_wifi_uuid() != previous_uuid:
                await self._run_cmd(
                    "nmcli", "--wait", "25", "con", "up", "uuid", previous_uuid, "ifname", "wlan0", timeout=30.0
                )
        else:
            active_uuid = await self._active_wifi_uuid()
            confirmed_profiles = await self._saved_wifi_profiles() if active_uuid else []
            confirmed = any(
                name == ssid and profile_id == active_uuid and active
                for name, profile_id, active in confirmed_profiles
            )
            if candidate_name and confirmed:
                name_rc, value, _ = await self._run_cmd(
                    "nmcli", "-g", "connection.uuid", "con", "show", "id", candidate_name, timeout=5.0
                )
                confirmed = name_rc == 0 and value.strip() == active_uuid
            if active_uuid and confirmed:
                warning = await self._persist_wifi_profile(active_uuid, bool(password))
            else:
                warning = "无法确认当前 Wi-Fi 配置是否已保存"
            if candidate_name and active_uuid and not warning:
                for old_uuid in existing:
                    if old_uuid != active_uuid:
                        await self._run_cmd("nmcli", "con", "delete", "uuid", old_uuid, timeout=5.0)
        return {
            "ok": rc == 0,
            "ssid": ssid,
            "ip": self._get_local_ip(),
            "stdout": stdout.strip(),
            "stderr": stderr.strip(),
            "warning": warning,
        }
