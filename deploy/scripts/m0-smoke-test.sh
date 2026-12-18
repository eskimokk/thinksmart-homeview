#!/usr/bin/env bash
# M0 Hardware & Base System Smoke Test for ThinkSmart View (CD-18781Y)
set -euo pipefail

echo "=== 1. Storage & Memory (8 GB eMMC / 2 GB RAM + zram) ==="
df -h /
free -h
swapon --show || true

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
  echo "No IIO proximity device found; checking /dev/i2c-*..."
  ls -l /dev/i2c-* 2>/dev/null || echo "WARN: No /dev/i2c-* nodes"
fi

echo ""
echo "=== 4. PipeWire 2ch WebRTC AEC & Dual-DMIC Check ==="
if command -v wpctl >/dev/null 2>&1; then
  wpctl status | grep -E "Sinks:|Sources:|thinksmart_aec" -A 4 || true
else
  echo "WARN: wpctl not found"
fi
if command -v pactl >/dev/null 2>&1; then
  pactl list short sources | grep -E "thinksmart_aec_mic|alsa_input" || true
  echo "Default sink: $(pactl get-default-sink 2>/dev/null || echo unknown)"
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

echo ""
echo "=== 6. Kiosk Runtime Binaries (greetd / cage / cog / mpv) ==="
for bin in greetd cage cog mpv nmcli bluetoothctl; do
  if command -v "$bin" >/dev/null 2>&1; then
    echo "OK: $bin -> $(command -v "$bin")"
  else
    echo "MISSING: $bin"
  fi
done

echo ""
echo "=== 7. Sudoers NOPASSWD Check (halt/reboot) ==="
sudo -l 2>/dev/null | grep -E "systemctl (halt|reboot)" || echo "WARN: NOPASSWD rule for systemctl halt/reboot not detected"
