#!/usr/bin/env bash
# On some cold boots libinput sees no devices at compositor startup even
# though the kernel has registered the panel and GPIO keys. Re-emit only
# input-device add events once Sway can receive them.
set -u

inputs_ready() {
  swaymsg -t get_inputs -r 2>/dev/null | /usr/bin/python3 -c '
import json, sys
try:
    devices = json.load(sys.stdin)
except (ValueError, TypeError):
    sys.exit(1)
sys.exit(not (any(d.get("type") == "touch" for d in devices)
              and any(d.get("name") == "gpio-keys" for d in devices)))
'
}

if [ "${1:-}" = "--check" ]; then
  inputs_ready
  exit $?
fi

for _ in 1 2 3; do
  sleep 2
  if inputs_ready; then
    exit 0
  fi
  sudo -n /usr/bin/udevadm trigger --action=add --subsystem-match=input --sysname-match=event\* || break
done

if ! inputs_ready; then
  echo "ThinkSmart input recovery: touchscreen or GPIO keys still missing" >&2
  exit 1
fi
