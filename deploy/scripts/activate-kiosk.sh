#!/usr/bin/env bash
# Test and switch the fresh Plasma image to the ThinkSmart kiosk in the current boot.
# Run after apply-device-config.sh --prepare-only. Retain SDDM until verification succeeds.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
export XDG_RUNTIME_DIR="/run/user/$(id -u)"

test -x "$REPO_DIR/deploy/kiosk/launch-sway.sh"
test -r "$REPO_DIR/deploy/kiosk/ensure-sway-inputs.sh"
/bin/bash -n "$REPO_DIR/deploy/kiosk/launch-sway.sh"
test -x "$REPO_DIR/backend/.venv/bin/uvicorn"
test -r "$REPO_DIR/frontend/dist/index.html"
grep -Fq 'command = "/bin/bash /home/ubuntu/thinksmart-desktop/deploy/kiosk/launch-sway.sh"' /etc/greetd/config.toml
/usr/bin/python3 -c "import gi; gi.require_version('Gtk', '4.0'); gi.require_version('WebKit', '6.0'); from gi.repository import Gtk, WebKit"
WLR_BACKENDS=headless WLR_LIBINPUT_NO_DEVICES=1 sway --validate --config "$HOME/.config/sway/config"
systemd-analyze --user verify "$HOME/.config/systemd/user/thinksmart-backend.service"
if systemctl is-active --quiet greetd.service; then
  echo "greetd is already active; this script is for switching from the original display." >&2
  exit 1
fi

legacy=(idle-blanker screen-wake screen-wake-daemon vcnl4200-proximity-daemon rotation-daemon)
system_legacy=(screen-wake screen-wake-daemon idle-blanker vcnl4200-proximity-daemon rotation-daemon)
previously_active=()
previously_system_active=()
newly_masked=()
newly_system_masked=()
previously_enabled=()
previously_system_enabled=()
saved_units=()
sddm_active=false
getty_active=false
backend_active=false
confirmed=false
systemctl is-active --quiet sddm.service && sddm_active=true
systemctl is-active --quiet getty@tty1.service && getty_active=true
systemctl --user is-active --quiet thinksmart-backend.service && backend_active=true

rollback() {
  local status=$?
  if [ "$confirmed" = true ]; then
    return
  fi
  echo "Kiosk activation failed; restoring the original display and services." >&2
  sudo systemctl disable --now greetd.service || true
  if [ "$backend_active" = false ]; then
    systemctl --user disable --now thinksmart-backend.service || true
  fi
  for service in "${newly_masked[@]}"; do
    systemctl --user unmask "$service.service" || true
  done
  for backup in "${saved_units[@]}"; do
    unit_name="${backup##*/}"
    unit_name="${unit_name%.*}"
    mv "$backup" "$HOME/.config/systemd/user/$unit_name" || true
  done
  systemctl --user daemon-reload || true
  for service in "${previously_enabled[@]}"; do
    systemctl --user enable "$service.service" || true
  done
  for service in "${previously_active[@]}"; do
    systemctl --user start "$service.service" || true
  done
  for service in "${newly_system_masked[@]}"; do
    sudo systemctl unmask "$service.service" || true
  done
  for service in "${previously_system_enabled[@]}"; do
    sudo systemctl enable "$service.service" || true
  done
  for service in "${previously_system_active[@]}"; do
    sudo systemctl start "$service.service" || true
  done
  if [ "$sddm_active" = true ]; then
    sudo systemctl enable --now sddm.service || true
  elif [ "$getty_active" = true ]; then
    sudo systemctl enable --now getty@tty1.service || true
  fi
  exit "$status"
}
trap rollback EXIT

for service in "${legacy[@]}"; do
  if systemctl --user is-active --quiet "$service.service"; then
    previously_active+=("$service")
    systemctl --user stop "$service.service"
  fi
done
for service in "${system_legacy[@]}"; do
  if systemctl is-active --quiet "$service.service" 2>/dev/null; then
    previously_system_active+=("$service")
    sudo systemctl stop "$service.service" || true
  fi
done

systemctl --user start thinksmart-backend.service
backend_ready=false
for _ in $(seq 1 45); do
  if curl -fsS --max-time 2 http://127.0.0.1:8765/api/health | grep -Eq '"spa_ready":[[:space:]]*true'; then
    backend_ready=true
    break
  fi
  sleep 1
done
test "$backend_ready" = true

if [ "$sddm_active" = true ]; then
  sudo systemctl stop sddm.service
fi
if [ "$getty_active" = true ]; then
  sudo systemctl stop getty@tty1.service
fi
sudo systemctl unmask --runtime greetd.service
sudo systemctl start greetd.service

display_ready=false
for _ in $(seq 1 30); do
  for socket in "$XDG_RUNTIME_DIR"/sway-ipc.*.sock; do
    if [ -S "$socket" ] && tree=$(timeout 2 swaymsg -s "$socket" -t get_tree) &&
       grep -Eq '"app_id":[[:space:]]*"local.thinksmart.kiosk"' <<< "$tree" &&
       SWAYSOCK="$socket" timeout 2 /bin/bash "$REPO_DIR/deploy/kiosk/ensure-sway-inputs.sh" --check; then
      display_ready=true
      break 2
    fi
  done
  sleep 1
done
test "$display_ready" = true

# Only change boot ownership after Sway has a kiosk window and the built-in inputs.
for service in "${legacy[@]}"; do
  if systemctl --user cat "$service.service" >/dev/null 2>&1; then
    if [ "$(systemctl --user is-enabled "$service.service" 2>/dev/null || true)" = masked ]; then
      continue
    fi
    if systemctl --user is-enabled --quiet "$service.service"; then
      previously_enabled+=("$service")
    fi
    systemctl --user disable "$service.service" || true
    unit="$HOME/.config/systemd/user/$service.service"
    if [ -e "$unit" ] || [ -L "$unit" ]; then
      if [ "$(readlink "$unit" 2>/dev/null || true)" != /dev/null ]; then
        mkdir -p "$HOME/.config/thinksmart/disabled-units"
        backup="$HOME/.config/thinksmart/disabled-units/$service.service.$(date +%s)"
        mv "$unit" "$backup"
        saved_units+=("$backup")
      fi
    fi
    systemctl --user mask "$service.service"
    newly_masked+=("$service")
  fi
done
for service in "${system_legacy[@]}"; do
  if systemctl cat "$service.service" >/dev/null 2>&1; then
    if [ "$(systemctl is-enabled "$service.service" 2>/dev/null || true)" = masked ]; then
      continue
    fi
    if systemctl is-enabled --quiet "$service.service" 2>/dev/null; then
      previously_system_enabled+=("$service")
    fi
    sudo systemctl disable --now "$service.service" 2>/dev/null || true
    sudo systemctl mask "$service.service" 2>/dev/null || true
    newly_system_masked+=("$service")
  fi
done
systemctl --user enable thinksmart-backend.service
sudo systemctl disable sddm.service 2>/dev/null || true
sudo systemctl disable getty@tty1.service 2>/dev/null || true
sudo systemctl enable --force greetd.service
confirmed=true
echo "Kiosk window, inputs, and backend verified. The new display is ready for a controlled reboot."
