#!/usr/bin/env bash
set -u

# Wait for Qualcomm DRM display node on cold boot
for _ in $(seq 1 40); do
  [ -e /dev/dri/card0 ] && break
  sleep 0.5
done
udevadm settle --timeout=8 || true
sleep 1

export WLR_LIBINPUT_NO_DEVICES=1

: > /tmp/kiosk.log
exec sway >>/tmp/kiosk.log 2>&1
