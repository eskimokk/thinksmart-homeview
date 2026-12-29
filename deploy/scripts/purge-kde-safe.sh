#!/usr/bin/env bash
# Safely purges KDE Plasma / SDDM / Apport / Baloo on ThinkSmart View (CD-18781Y)
# ONLY after verifying that greetd Kiosk, system-wide Wi-Fi (no KWallet), and SSH
# will survive a cold reboot. Exits non-zero if any anti-lockout check fails.
set -euo pipefail

export XDG_RUNTIME_DIR="/run/user/$(id -u)"

echo "==> [1/4] Pre-purge safety gate (Wi-Fi system-wide secret, SSH, greetd)..."
if ! systemctl is-active --quiet greetd.service && ! pgrep -x greetd >/dev/null 2>&1; then
  echo "ABORT: greetd is not running. Run activate-kiosk.sh first." >&2
  exit 1
fi
if ! systemctl is-enabled --quiet ssh.service 2>/dev/null && ! systemctl is-enabled --quiet ssh.socket 2>/dev/null; then
  echo "ABORT: SSH service/socket is not enabled." >&2
  exit 1
fi

ACTIVE_WIFI="$(nmcli -t -f UUID,DEVICE con show --active 2>/dev/null | awk -F: '$2=="wlan0"{print $1; exit}' || true)"
if [ -n "$ACTIVE_WIFI" ]; then
  PSK_FLAGS="$(nmcli -g 802-11-wireless-security.psk-flags con show uuid "$ACTIVE_WIFI" 2>/dev/null || echo "")"
  PSK_FLAGS="${PSK_FLAGS%% *}"
  if [ -n "$PSK_FLAGS" ] && [ "$PSK_FLAGS" != "0" ] && [ "$PSK_FLAGS" != "--" ]; then
    WIFI_PSK="$(sudo nmcli -s -e no -g 802-11-wireless-security.psk con show uuid "$ACTIVE_WIFI" 2>/dev/null || echo "")"
    if [ -n "$WIFI_PSK" ]; then
      echo "Migrating Wi-Fi '$ACTIVE_WIFI' secret from KWallet (psk-flags=$PSK_FLAGS) to system-wide storage..."
      sudo nmcli con mod uuid "$ACTIVE_WIFI" \
        802-11-wireless-security.psk-flags 0 \
        802-11-wireless-security.psk "$WIFI_PSK" \
        connection.permissions "" \
        connection.autoconnect yes
    else
      echo "ABORT: Wi-Fi '$ACTIVE_WIFI' still relies on KWallet (psk-flags=$PSK_FLAGS) and secret could not be extracted." >&2
      echo "Reconnect using the Wi-Fi SSID and password before purging KDE!" >&2
      exit 1
    fi
  else
    sudo nmcli con mod uuid "$ACTIVE_WIFI" connection.permissions "" connection.autoconnect yes
  fi
fi

echo "==> [2/4] Protecting runtime packages and disabling KDE Neon repo..."
if [ -f /etc/apt/sources.list.d/plasmon.sources ]; then
  sudo sed -i 's/^Enabled:.*/Enabled: no/' /etc/apt/sources.list.d/plasmon.sources
fi
sudo rm -f /etc/apt/preferences.d/99-neon.pref

sudo apt-mark manual \
  network-manager openssh-server pipewire pipewire-alsa pipewire-pulse pipewire-bin \
  wireplumber bluez libspa-0.2-bluetooth greetd sway swaybg mpv \
  python3-gi gir1.2-gtk-4.0 gir1.2-webkit-6.0 \
  gstreamer1.0-plugins-base gstreamer1.0-plugins-good fonts-noto-cjk \
  pulseaudio-utils libspeexdsp1 libportaudio2 python3-venv rsync zram-tools \
  iw wireless-regdb sudo curl ca-certificates alsa-utils alsa-ucm-conf 2>/dev/null || true

echo "==> [3/4] Purging KDE Plasma / SDDM / Baloo / DrKonqi / Apport..."
sudo env DEBIAN_FRONTEND=noninteractive apt-get purge -y \
  'sddm*' 'plasma-desktop*' 'plasma-workspace*' 'plasma-mobile*' 'plasma-nm*' \
  'plasma-pa*' 'kwin*' 'baloo*' 'drkonqi*' 'konsole*' 'dolphin*' 'discover*' \
  'kde-plasma-*' 'kde-config-*' 'apport*' 2>/dev/null || true
sudo env DEBIAN_FRONTEND=noninteractive apt-get autoremove -y --purge
sudo apt-get clean

echo "==> [4/4] Re-binding display-manager.service -> greetd & running post-purge anti-lockout checks..."
# Critical: sddm.postrm can delete /etc/systemd/system/display-manager.service!
sudo systemctl disable sddm.service 2>/dev/null || true
sudo systemctl disable getty@tty1.service 2>/dev/null || true
sudo systemctl enable --force greetd.service
sudo systemctl daemon-reload

DM_TARGET="$(readlink -f /etc/systemd/system/display-manager.service 2>/dev/null || true)"
if [[ "$DM_TARGET" != */greetd.service ]]; then
  echo "ABORT: display-manager.service points to '$DM_TARGET' instead of greetd.service!" >&2
  exit 1
fi
echo "PASS: display-manager.service -> $DM_TARGET"

if ! systemctl is-enabled --quiet NetworkManager.service; then
  echo "ABORT: NetworkManager.service is not enabled!" >&2
  exit 1
fi
echo "PASS: NetworkManager.service enabled"

if ! systemctl is-enabled --quiet ssh.service 2>/dev/null && ! systemctl is-enabled --quiet ssh.socket 2>/dev/null; then
  echo "ABORT: SSH is not enabled!" >&2
  exit 1
fi
echo "PASS: SSH enabled"

if [ -n "$ACTIVE_WIFI" ]; then
  CHECK_FLAGS="$(nmcli -g 802-11-wireless-security.psk-flags con show uuid "$ACTIVE_WIFI" 2>/dev/null || echo "")"
  CHECK_FLAGS="${CHECK_FLAGS%% *}"
  CHECK_PERMS="$(nmcli -g connection.permissions con show uuid "$ACTIVE_WIFI" 2>/dev/null || echo "")"
  CHECK_AUTO="$(nmcli -g connection.autoconnect con show uuid "$ACTIVE_WIFI" 2>/dev/null || echo "")"
  if [ -n "$CHECK_FLAGS" ] && [ "$CHECK_FLAGS" != "0" ] && [ "$CHECK_FLAGS" != "--" ]; then
    echo "ABORT: Wi-Fi '$ACTIVE_WIFI' psk-flags='$CHECK_FLAGS' (expected 0)!" >&2
    exit 1
  fi
  if [ -n "$CHECK_PERMS" ] && [ "$CHECK_PERMS" != "--" ]; then
    echo "ABORT: Wi-Fi '$ACTIVE_WIFI' has user-scoped permissions='$CHECK_PERMS'!" >&2
    exit 1
  fi
  if [ "$CHECK_AUTO" != "yes" ]; then
    echo "ABORT: Wi-Fi '$ACTIVE_WIFI' is not configured to auto-connect!" >&2
    exit 1
  fi
  echo "PASS: Wi-Fi '$ACTIVE_WIFI' system-wide (psk-flags=${CHECK_FLAGS:-open}, autoconnect=$CHECK_AUTO)"
fi

if [ -f /etc/systemd/system/tmp.mount ]; then
  systemd-analyze verify /etc/systemd/system/tmp.mount 2>&1 || true
  if grep -qE '^After=.*swap\.target' /etc/systemd/system/tmp.mount; then
    echo "ABORT: tmp.mount contains ordering cycle After=swap.target!" >&2
    exit 1
  fi
  echo "PASS: tmp.mount verified (no swap.target cycle)"
fi

echo ""
echo "ALL ANTI-LOCKOUT CHECKS PASSED! Safe to reboot (sudo systemctl reboot)."
df -h /
