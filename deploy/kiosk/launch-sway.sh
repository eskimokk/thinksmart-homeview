#!/usr/bin/env bash
set -u

# Wait for Qualcomm DRM display node on cold boot
for _ in $(seq 1 40); do
  [ -e /dev/dri/card0 ] && break
  sleep 0.5
done
sleep 1

export WLR_LIBINPUT_NO_DEVICES=1
export GSK_RENDERER=cairo
export WEBKIT_DISABLE_DMABUF_RENDERER=1
export WEBKIT_DISABLE_COMPOSITING_MODE=1

exec sway >/tmp/kiosk.log 2>&1
