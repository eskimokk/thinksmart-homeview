#!/usr/bin/env bash
# M0 Hardware & Base System Smoke Test for ThinkSmart View (CD-18781Y)
set -euo pipefail

echo "=== 1. Storage, eMMC Health, Memory, Crash-Dump Guard & Runtime tmpfs ==="
df -h /
if [ -r /sys/block/mmcblk0/device/life_time ]; then
  echo "eMMC health: life_time=$(cat /sys/block/mmcblk0/device/life_time) pre_eol_info=$(cat /sys/block/mmcblk0/device/pre_eol_info 2>/dev/null || echo n/a) ro=$(cat /sys/block/mmcblk0/ro 2>/dev/null || echo n/a)"
fi
free -h
swapon --show || true
findmnt -n -o TARGET,FSTYPE,SIZE,AVAIL /tmp "/run/user/$(id -u)" 2>/dev/null || true
if systemctl is-enabled --quiet tmp.mount 2>/dev/null; then
  echo "OK: /tmp tmpfs mount unit enabled (192M cap; active after reboot)"
else
  echo "WARN: tmp.mount not enabled (/tmp writes will hit 8 GB eMMC)"
fi
if [ -f /etc/systemd/coredump.conf.d/99-no-coredump.conf ]; then
  echo "OK: systemd-coredump storage disabled"
else
  echo "WARN: Missing /etc/systemd/coredump.conf.d/99-no-coredump.conf (crash dumps can exhaust 2 GB RAM / 8 GB eMMC)"
fi
if [ -f /etc/default/apport ] && grep -q '^enabled=1' /etc/default/apport; then
  echo "WARN: apport is still enabled (disable to prevent OOM crash-dump storms on 2 GB RAM)"
else
  echo "OK: apport disabled"
fi

echo ""
echo "=== 2. Backlight Node & Write Permission ==="
if ls /sys/class/backlight/* >/dev/null 2>&1; then
  for bl in /sys/class/backlight/*; do
    echo "Found backlight: $bl (max=$(cat "$bl/max_brightness"), cur=$(cat "$bl/brightness"))"
    ls -l "$bl/brightness"
  done
else
  echo "WARN: No /sys/class/backlight/* found"
fi

if systemctl is-active --quiet screen-wake.service 2>/dev/null; then
  echo "WARN: upstream screen-wake.service is active (conflicts with ThinkSmart SleepShield backlight state; disable with: sudo systemctl disable --now screen-wake.service)"
else
  echo "OK: upstream screen-wake.service is inactive (no backlight split-brain)"
fi
echo ""
echo "=== 3. VCNL4200 Proximity / Ambient Light (IIO preferred, I2C fallback) ==="
FOUND_IIO=0
for dev in /sys/bus/iio/devices/iio:device*; do
  [ -e "$dev" ] || continue
  NAME=$(cat "$dev/name" 2>/dev/null || echo "unknown")
  if [ -f "$dev/in_proximity_raw" ]; then
    FOUND_IIO=1
    PROX=$(cat "$dev/in_proximity_raw" 2>/dev/null || echo "err")
    LUX=$(cat "$dev/in_illuminance_raw" 2>/dev/null || echo "n/a")
    echo "IIO sensor: $dev ($NAME) -> proximity=$PROX, illuminance=$LUX"
  fi
done
if [ "$FOUND_IIO" -eq 0 ]; then
  echo "No IIO proximity device found; the Rickx image uses VCNL4200 on i2c-0, address 0x51."
  ls -l /dev/i2c-* 2>/dev/null || echo "WARN: No /dev/i2c-* nodes"
fi
if command -v curl >/dev/null 2>&1; then
  curl -fsS --max-time 3 http://127.0.0.1:8765/api/system/info || echo "WARN: backend unavailable"
  echo
fi
for service in idle-blanker vcnl4200-proximity-daemon screen-wake-daemon rotation-daemon; do
  if systemctl --user is-active --quiet "$service.service"; then
    echo "WARN: $service is active and may compete with the backend"
  fi
done

echo ""
echo "=== 4. PipeWire S16LE Audio & Dual-DMIC Check ==="
if command -v wpctl >/dev/null 2>&1; then
  wpctl status | grep -E "Sinks:|Sources:" -A 4 || true
else
  echo "WARN: wpctl not found"
fi
if command -v pactl >/dev/null 2>&1; then
  echo "Sinks:"
  pactl list short sinks || true
  echo "Sources:"
  pactl list short sources | grep -E "alsa_input|thinksmart" || true
  echo "Default sink: $(pactl get-default-sink 2>/dev/null || echo unknown)"
  echo "Default source: $(pactl get-default-source 2>/dev/null || echo unknown)"
  pactl list short sinks | grep -E 'alsa_output.platform-c051000.*s16le 2ch 48000Hz' || echo "WARN: built-in S16LE stereo sink missing"
  pactl list short sources | grep -E 'alsa_input.platform-c051000.*s16le 2ch 48000Hz' || echo "WARN: built-in S16LE stereo DMIC source missing"
fi
if command -v amixer >/dev/null 2>&1; then
  for control in 'TX1 Digital Volume' 'TX2 Digital Volume'; do
    gain=$(amixer -c cd18781y cget "name=$control" 2>/dev/null | awk -F= '/: values=/{print $2; exit}' || true)
    if [ "$gain" = 105 ]; then
      echo "OK: $control = 105 (+21 dB)"
    else
      echo "WARN: $control = ${gain:-unknown}; expected 105 after backend starts"
    fi
  done
else
  echo "WARN: amixer missing (install alsa-utils for DMIC gain recovery)"
fi
if [ -f "$HOME/.config/wireplumber/main.lua.d/55-thinksmart-s16.lua" ]; then
  echo "OK: WirePlumber 0.4 S16LE Lua rule installed (priority 55 < 90-enable-all.lua)"
else
  echo "WARN: Missing ~/.config/wireplumber/main.lua.d/55-thinksmart-s16.lua (TAS5782M S24 will be near-silent)"
fi
if [ -f "$HOME/.config/wireplumber/main.lua.d/99-thinksmart-s16.lua" ]; then
  echo "WARN: Legacy 99-thinksmart-s16.lua detected (priority >= 90 runs after 90-enable-all.lua; remove it)"
fi
if [ -f "$HOME/.config/wireplumber/bluetooth.lua.d/55-thinksmart-bluetooth.lua" ]; then
  echo "OK: WirePlumber 0.4 Bluetooth A2DP-only rule installed (prevents HFP mic hijack)"
else
  echo "WARN: Missing ~/.config/wireplumber/bluetooth.lua.d/55-thinksmart-bluetooth.lua"
fi
if [ -f "$HOME/.config/pipewire/pipewire.conf.d/99-thinksmart-aec.conf" ]; then
  echo "WARN: Legacy 99-thinksmart-aec.conf detected (can crash q6asm-dai on cd-18781y; remove it)"
fi
if command -v parec >/dev/null && ldconfig -p | grep 'libspeexdsp.so.1' >/dev/null; then
  echo "OK: native speaker monitor and SpeexDSP software AEC dependencies installed"
else
  echo "WARN: software AEC dependencies unavailable (raw microphone fallback)"
fi
if [ -f "$HOME/.config/systemd/user/tas5782m-preinit.service" ]; then
  if grep -q "Front_Left.wav" "$HOME/.config/systemd/user/tas5782m-preinit.service"; then
    echo "WARN: tas5782m-preinit.service still plays Front_Left.wav at boot (re-run apply-device-config.sh for silent warmup)"
  else
    echo "OK: tas5782m-preinit.service uses silent S16LE warmup"
  fi
fi
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
MDTC_MODEL="$REPO_ROOT/backend/models/kws_mdtc_xiaomiao.onnx"
MDTC_SHA="$REPO_ROOT/backend/models/kws_mdtc_xiaomiao.sha256"
if [ -f "$MDTC_MODEL" ] && [ -f "$MDTC_SHA" ]; then
  if command -v sha256sum >/dev/null 2>&1; then
    SHA_OK=$( (cd "$REPO_ROOT/backend/models" && sha256sum -c "$(basename "$MDTC_SHA")" >/dev/null 2>&1) && echo 1 || echo 0 )
  elif command -v shasum >/dev/null 2>&1; then
    SHA_OK=$( (cd "$REPO_ROOT/backend/models" && shasum -a 256 -c "$(basename "$MDTC_SHA")" >/dev/null 2>&1) && echo 1 || echo 0 )
  else
    SHA_OK=0
  fi
  if [ "$SHA_OK" = "1" ]; then
    echo "OK: default MDTC wake-word model verified (kws_mdtc_xiaomiao.onnx)"
  else
    echo "WARN: default MDTC wake-word model SHA-256 mismatch ($MDTC_MODEL)"
  fi
else
  echo "WARN: default MDTC wake-word model missing ($MDTC_MODEL)"
fi
if [ -x "$REPO_ROOT/backend/.venv/bin/python" ]; then
  if "$REPO_ROOT/backend/.venv/bin/python" -c "import onnxruntime" >/dev/null 2>&1; then
    echo "OK: onnxruntime available in backend/.venv"
  else
    echo "WARN: onnxruntime missing in backend/.venv (install with: pip install 'onnxruntime>=1.19.0')"
  fi
fi

echo ""
echo "=== 5. Bluetooth & Wi-Fi 5GHz Coexistence Check ==="
if command -v bluetoothctl >/dev/null 2>&1; then
  bluetoothctl show | grep -E "Powered:|Discoverable:|Pairable:" || true
else
  echo "WARN: bluetoothctl not found (install bluez libspa-0.2-bluetooth)"
fi
if command -v iw >/dev/null 2>&1; then
  iw reg get | head -n 4 || true
fi
if [ -f /etc/modprobe.d/99-thinksmart-regdom.conf ]; then
  echo "OK: Persistent CN Wi-Fi regdom configured (/etc/modprobe.d/99-thinksmart-regdom.conf)"
else
  echo "WARN: Missing /etc/modprobe.d/99-thinksmart-regdom.conf (5 GHz high channels may disappear after reboot)"
fi
if systemctl is-active --quiet thinksmart-wifi-watchdog.timer 2>/dev/null; then
  echo "OK: Wi-Fi keepalive/zombie-link watchdog timer active (every 90s)"
else
  echo "WARN: thinksmart-wifi-watchdog.timer is not active (enterprise AP inactivity may drop ath10k_sdio overnight)"
fi
TZ_NOW="$(timedatectl show -p Timezone --value 2>/dev/null || cat /etc/timezone 2>/dev/null || echo unknown)"
if [ "$TZ_NOW" = "Asia/Shanghai" ]; then
  echo "OK: System timezone is Asia/Shanghai ($(date '+%F %T %Z'))"
else
  echo "WARN: System timezone is '$TZ_NOW' (expected Asia/Shanghai; run: sudo timedatectl set-timezone Asia/Shanghai)"
fi
if command -v nmcli >/dev/null 2>&1; then
  SCAN_PERM="$(nmcli -t -f PERMISSION,VALUE general permissions 2>/dev/null | awk -F: '$1=="org.freedesktop.NetworkManager.wifi.scan"{print $2}')"
  MOD_PERM="$(nmcli -t -f PERMISSION,VALUE general permissions 2>/dev/null | awk -F: '$1=="org.freedesktop.NetworkManager.settings.modify.system"{print $2}')"
  if [ "$SCAN_PERM" = "yes" ] && [ "$MOD_PERM" = "yes" ]; then
    echo "OK: nmcli Polkit permissions active (wifi.scan=yes, settings.modify.system=yes)"
  else
    echo "WARN: nmcli Polkit permissions insufficient (wifi.scan=${SCAN_PERM:-unknown}, modify.system=${MOD_PERM:-unknown}; install deploy/polkit/45-thinksmart-networkmanager.rules)"
  fi
fi

echo ""
echo "=== 6. Kiosk Runtime Binaries (greetd / sway / WebKitGTK 6.0 / mpv) ==="
for bin in greetd sway mpv nmcli bluetoothctl; do
  if command -v "$bin" >/dev/null 2>&1; then
    echo "OK: $bin -> $(command -v "$bin")"
  else
    echo "MISSING: $bin"
  fi
done
launcher=/home/ubuntu/thinksmart-desktop/deploy/kiosk/launch-sway.sh
if [ -r "$launcher" ] && [ -x "$launcher" ] && /bin/bash -n "$launcher"; then
  echo "OK: Sway launcher is readable, executable and has valid shell syntax"
else
  echo "MISSING/BROKEN: $launcher (restore execute permission with chmod +x)"
fi
kiosk_launcher=/home/ubuntu/thinksmart-desktop/deploy/kiosk/launch-kiosk.py
if [ -r "$kiosk_launcher" ] && grep -Fq "$kiosk_launcher" ~/.config/sway/config; then
  echo "OK: Sway uses the supervised GPU kiosk launcher"
else
  echo "WARN: install the updated deploy/sway/config and GPU kiosk launcher"
fi
if [ -r /etc/greetd/config.toml ] && grep -Fq 'command = "/bin/bash /home/ubuntu/thinksmart-desktop/deploy/kiosk/launch-sway.sh"' /etc/greetd/config.toml; then
  echo "OK: greetd uses /bin/bash to launch Sway"
else
  echo "WARN: install the updated deploy/greetd/config.toml before rebooting"
fi
if systemctl is-active --quiet greetd.service; then
  sway_socket="$(find "/run/user/$(id -u)" -maxdepth 1 -type s -name 'sway-ipc*.sock' -print -quit 2>/dev/null || true)"
  if [ -n "$sway_socket" ] && SWAYSOCK="$sway_socket" swaymsg -t get_inputs -r 2>/dev/null | /usr/bin/python3 -c '
import json, sys
try:
    devices = json.load(sys.stdin)
except (ValueError, TypeError):
    sys.exit(1)
sys.exit(not (any(d.get("type") == "touch" for d in devices)
              and any(d.get("name") == "gpio-keys" for d in devices)))
'; then
    echo "OK: Sway has registered the touchscreen and GPIO keys"
  else
    echo "WARN: Sway input devices missing (check ensure-sway-inputs.sh and sudoers)"
  fi
fi
if /usr/bin/python3 -c "import gi; gi.require_version('Gtk', '4.0'); gi.require_version('WebKit', '6.0'); from gi.repository import Gtk, WebKit" 2>/dev/null; then
  echo "OK: WebKitGTK 6.0 (python3-gi + Gtk 4.0 + WebKit 6.0)"
else
  echo "MISSING: WebKitGTK 6.0 (install python3-gi gir1.2-gtk-4.0 gir1.2-webkit-6.0)"
fi
if command -v fc-list >/dev/null 2>&1 && [ -n "$(fc-list :lang=zh 2>/dev/null || true)" ]; then
  echo "OK: CJK font available -> $(fc-match 'sans-serif:lang=zh-cn' 2>/dev/null || echo installed)"
else
  echo "WARN: No CJK font in fontconfig (Chinese renders as tofu boxes; run: sudo apt-get install -y --reinstall fonts-noto-cjk && sudo fc-cache -fv)"
fi

echo ""
echo "=== 7. Sudoers NOPASSWD Check (halt/reboot) ==="
sudo -l 2>/dev/null | grep -E "systemctl (halt|reboot)" || echo "WARN: NOPASSWD rule for systemctl halt/reboot not detected"
