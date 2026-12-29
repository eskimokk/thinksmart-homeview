#!/usr/bin/env bash
# Idempotent system configuration script for Lenovo ThinkSmart View (CD-18781Y, Ubuntu 24.04 ARM64).
# Run on the device as user `ubuntu`: bash deploy/scripts/apply-device-config.sh
set -euo pipefail

if [ "${1:-}" != "" ] && [ "${1:-}" != "--prepare-only" ]; then
  echo "Usage: bash deploy/scripts/apply-device-config.sh [--prepare-only]" >&2
  exit 2
fi
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
export XDG_RUNTIME_DIR="/run/user/$(id -u)"

echo "==> [1/7] Applying udev hardware permissions & sudoers..."
sudo cp "$REPO_DIR/deploy/udev/99-thinksmart-hardware.rules" /etc/udev/rules.d/
sudo udevadm control --reload-rules
sudo udevadm trigger --action=add --subsystem-match=backlight
sudo udevadm trigger --subsystem-match=i2c-dev
sudo udevadm settle
sudo usermod -aG video,i2c,netdev,input ubuntu

sudo mkdir -p /etc/polkit-1/rules.d
sudo cp "$REPO_DIR/deploy/polkit/45-thinksmart-networkmanager.rules" /etc/polkit-1/rules.d/45-thinksmart-networkmanager.rules
sudo chmod 644 /etc/polkit-1/rules.d/45-thinksmart-networkmanager.rules

sudo cp "$REPO_DIR/deploy/sudoers/thinksmart" /etc/sudoers.d/thinksmart
sudo chmod 440 /etc/sudoers.d/thinksmart
sudo visudo -cf /etc/sudoers.d/thinksmart

echo "==> [2/7] Applying console quiet sysctl, Asia/Shanghai timezone, NTP, Wi-Fi powersave off, watchdog & CN regdom..."
sudo timedatectl set-timezone Asia/Shanghai 2>/dev/null || true
sudo mkdir -p /etc/systemd/timesyncd.conf.d
sudo cp "$REPO_DIR/deploy/systemd/99-thinksmart-timesync.conf" /etc/systemd/timesyncd.conf.d/99-thinksmart-timesync.conf
sudo systemctl restart systemd-timesyncd 2>/dev/null || true
sudo cp "$REPO_DIR/deploy/sysctl/99-quiet-console.conf" /etc/sysctl.d/99-quiet-console.conf
sudo sysctl -p /etc/sysctl.d/99-quiet-console.conf >/dev/null
sudo cp "$REPO_DIR/deploy/network/99-wifi-powersave-off.conf" /etc/NetworkManager/conf.d/99-wifi-powersave-off.conf
chmod +x "$REPO_DIR/deploy/scripts/wifi-watchdog.sh"
sudo cp "$REPO_DIR/deploy/systemd/thinksmart-wifi-watchdog.service" /etc/systemd/system/thinksmart-wifi-watchdog.service
sudo cp "$REPO_DIR/deploy/systemd/thinksmart-wifi-watchdog.timer" /etc/systemd/system/thinksmart-wifi-watchdog.timer
sudo systemctl daemon-reload
sudo systemctl enable --now thinksmart-wifi-watchdog.timer 2>/dev/null || true
# Migrate active Wi-Fi secret out of KDE KWallet (psk-flags=1) into system-wide
# NetworkManager storage so Wi-Fi still auto-connects after KDE/SDDM is removed.
if command -v nmcli >/dev/null 2>&1; then
  ACTIVE_WIFI_CONN="$(nmcli -t -f UUID,DEVICE con show --active 2>/dev/null | awk -F: '$2=="wlan0"{print $1; exit}' || true)"
  if [ -n "$ACTIVE_WIFI_CONN" ]; then
    PSK_FLAGS="$(nmcli -g 802-11-wireless-security.psk-flags con show uuid "$ACTIVE_WIFI_CONN" 2>/dev/null || echo "")"
    PSK_FLAGS="${PSK_FLAGS%% *}"
    if [ -n "$PSK_FLAGS" ] && [ "$PSK_FLAGS" != "0" ] && [ "$PSK_FLAGS" != "--" ]; then
      WIFI_PSK="$(sudo nmcli -s -e no -g 802-11-wireless-security.psk con show uuid "$ACTIVE_WIFI_CONN" 2>/dev/null || echo "")"
      if [ -n "$WIFI_PSK" ]; then
        sudo nmcli con mod uuid "$ACTIVE_WIFI_CONN" 802-11-wireless-security.psk-flags 0 802-11-wireless-security.psk "$WIFI_PSK" connection.permissions "" connection.autoconnect yes || true
      else
        echo "WARN: Wi-Fi '$ACTIVE_WIFI_CONN' uses agent-stored password (psk-flags=$PSK_FLAGS); reconnect via nmcli or UI before removing KDE." >&2
      fi
    fi
  fi
fi
sudo cp "$REPO_DIR/deploy/modprobe/99-thinksmart-regdom.conf" /etc/modprobe.d/99-thinksmart-regdom.conf
if [ -d /etc/ssh/sshd_config.d ]; then
  sudo cp "$REPO_DIR/deploy/ssh/99-thinksmart-ipqos.conf" /etc/ssh/sshd_config.d/99-thinksmart-ipqos.conf
  sudo systemctl reload ssh 2>/dev/null || sudo systemctl reload sshd 2>/dev/null || true
fi
if command -v iw >/dev/null 2>&1; then
  sudo iw reg set CN || true
fi

echo "==> [3/7] Configuring 1 GB zram, volatile RAM-only journald (zero eMMC log wear) & disabling crash-dump storms..."
sudo tee /etc/default/zramswap >/dev/null <<'EOF'
ALGO=lz4
SIZE=1024
PRIORITY=100
EOF
if systemctl list-unit-files zramswap.service >/dev/null 2>&1; then
  sudo systemctl enable zramswap || true
  if ! sudo systemctl restart zramswap 2>/dev/null; then
    sudo swapoff /dev/zram0 2>/dev/null || true
    sudo zramctl --reset /dev/zram0 2>/dev/null || true
    sudo systemctl start zramswap || true
  fi
fi
sudo mkdir -p /etc/systemd/journald.conf.d /etc/systemd/coredump.conf.d
printf '[Journal]\nStorage=volatile\nRuntimeMaxUse=16M\nMaxLevelStore=info\n' | sudo tee /etc/systemd/journald.conf.d/size.conf >/dev/null
sudo systemctl restart systemd-journald
sudo rm -rf /var/log/journal 2>/dev/null || true
sudo cp "$REPO_DIR/deploy/systemd/99-no-coredump.conf" /etc/systemd/coredump.conf.d/99-no-coredump.conf
sudo cp "$REPO_DIR/deploy/systemd/tmp.mount" /etc/systemd/system/tmp.mount
sudo systemctl daemon-reload
systemd-analyze verify /etc/systemd/system/tmp.mount >/dev/null 2>&1 || true
# Enable for next boot only (never --now over a live session with open /tmp sockets).
sudo systemctl enable tmp.mount >/dev/null 2>&1 || true
if [ -f /etc/default/apport ]; then
  sudo sed -i 's/^enabled=1/enabled=0/' /etc/default/apport
fi
sudo systemctl disable --now apport.service apport-autoreport.path apport-autoreport.timer 2>/dev/null || true
sudo rm -rf /var/lib/systemd/coredump/* /var/crash/* 2>/dev/null || true
if command -v balooctl6 >/dev/null 2>&1; then
  balooctl6 disable >/dev/null 2>&1 || true
elif command -v balooctl >/dev/null 2>&1; then
  balooctl disable >/dev/null 2>&1 || true
fi

echo "==> [4/7] Applying WirePlumber 0.4 S16LE & Bluetooth A2DP-only rules (priority < 90)..."
rm -f ~/.config/pipewire/pipewire.conf.d/99-thinksmart-aec.conf*
rm -f ~/.config/wireplumber/main.lua.d/99-thinksmart-s16.lua
mkdir -p ~/.config/wireplumber/main.lua.d ~/.config/wireplumber/bluetooth.lua.d
cp "$REPO_DIR/deploy/wireplumber/55-thinksmart-s16.lua" ~/.config/wireplumber/main.lua.d/55-thinksmart-s16.lua
cp "$REPO_DIR/deploy/wireplumber/55-thinksmart-bluetooth.lua" ~/.config/wireplumber/bluetooth.lua.d/55-thinksmart-bluetooth.lua
systemctl --user restart wireplumber.service 2>/dev/null || true
sleep 1
# Preserve the working UCM HiFi profile, Bluetooth/default sink and volume.
# Select HiFi explicitly if the upstream card is already present.
if command -v pactl >/dev/null && pactl list short cards | grep -q 'alsa_card.platform-c051000.sound-card'; then
  pactl set-card-profile alsa_card.platform-c051000.sound-card HiFi || true
fi

echo "==> [5/7] Configuring sway (270° landscape + touch map + volume HUD keys), CJK fonts & kiosk scripts..."
if command -v fc-list >/dev/null 2>&1 && [ -z "$(fc-list :lang=zh 2>/dev/null || true)" ]; then
  echo "Detected missing CJK font files (rickx image strips /usr/share/fonts/opentype/noto); reinstalling fonts-noto-cjk..."
  sudo env DEBIAN_FRONTEND=noninteractive apt-get purge -y fonts-noto-cjk-extra 2>/dev/null || true
  sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y --reinstall fonts-noto-cjk || true
  sudo apt-mark manual fonts-noto-cjk 2>/dev/null || true
  sudo apt-get clean || true
  sudo fc-cache -fv >/dev/null 2>&1 || true
fi
chmod +x "$REPO_DIR/deploy/kiosk/launch-sway.sh" "$REPO_DIR/deploy/kiosk/launch-kiosk.py" "$REPO_DIR/deploy/kiosk/thinksmart-kiosk.py"
if [ -f "$HOME/.config/gtk-4.0/settings.ini" ]; then
  sed -i '/^gtk-modules=/d' "$HOME/.config/gtk-4.0/settings.ini"
fi
mkdir -p ~/.config/sway
cp "$REPO_DIR/deploy/sway/config" ~/.config/sway/config
test -x "$REPO_DIR/deploy/kiosk/launch-sway.sh"
/bin/bash -n "$REPO_DIR/deploy/kiosk/launch-sway.sh"
sudo cp "$REPO_DIR/deploy/greetd/config.toml" /etc/greetd/config.toml

echo "==> [6/7] Enabling FastAPI user backend & silent TAS5782M warm-up services (linger enabled)..."
# Software AEC reads the native speaker monitor and requires SpeexDSP.
if ! command -v parec >/dev/null || ! ldconfig -p | grep 'libspeexdsp.so.1' >/dev/null; then
  sudo apt-get update
  sudo apt-get install -y pulseaudio-utils libspeexdsp1
  sudo apt-get clean || true
fi
sudo loginctl enable-linger ubuntu
mkdir -p ~/.config/systemd/user
cp "$REPO_DIR/deploy/systemd/thinksmart-backend.service" ~/.config/systemd/user/thinksmart-backend.service
cp "$REPO_DIR/deploy/systemd/tas5782m-preinit.service" ~/.config/systemd/user/tas5782m-preinit.service
systemctl --user daemon-reload
systemctl --user enable tas5782m-preinit.service >/dev/null 2>&1 || true

if [ "${1:-}" = "--prepare-only" ]; then
  echo "Preparation complete. Run bash deploy/scripts/activate-kiosk.sh to test and switch displays."
  exit 0
fi

# Our backend takes ownership of backlight and VCNL4200 polling.
for sys_service in screen-wake screen-wake-daemon idle-blanker vcnl4200-proximity-daemon rotation-daemon; do
  if systemctl cat "$sys_service.service" >/dev/null 2>&1; then
    sudo systemctl disable --now "$sys_service.service" 2>/dev/null || true
    sudo systemctl mask "$sys_service.service" 2>/dev/null || true
  fi
done
for service in idle-blanker screen-wake screen-wake-daemon vcnl4200-proximity-daemon rotation-daemon; do
  if systemctl --user cat "$service.service" >/dev/null 2>&1; then
    systemctl --user disable --now "$service.service" || true
    unit="$HOME/.config/systemd/user/$service.service"
    if [ -e "$unit" ] || [ -L "$unit" ]; then
      if [ "$(readlink "$unit" 2>/dev/null || true)" != /dev/null ]; then
        mkdir -p "$HOME/.config/thinksmart/disabled-units"
        mv "$unit" "$HOME/.config/thinksmart/disabled-units/$service.service.$(date +%s)"
      fi
    fi
    systemctl --user mask "$service.service"
  fi
done
systemctl --user enable thinksmart-backend.service

echo "==> [7/7] Disabling getty@tty1 and enabling greetd..."
sudo systemctl disable --now getty@tty1.service 2>/dev/null || true
sudo systemctl disable --now sddm.service 2>/dev/null || true
sudo systemctl enable greetd

echo ""
echo "Done! Run 'sudo systemctl reboot' once so video/i2c groups, WirePlumber S16LE, and greetd take full effect."
