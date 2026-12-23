#!/usr/bin/env bash
# ThinkSmart View (ath10k_sdio) Wi-Fi keepalive & zombie-link self-healing watchdog.
# 1) Sends a single gateway ping every run (~90s) to prevent enterprise APs from
#    kicking idle devices with Reason 4 (DISASSOC_DUE_TO_INACTIVITY).
# 2) If wlan0 appears connected at L2/NM but fails 3 consecutive gateway pings
#    (classic ath10k_sdio `failed to install key -110` zombie state), cleanly
#    reconnects the active NetworkManager profile.
set -euo pipefail
export LC_ALL=C

IFACE="wlan0"
STATE="$(nmcli -t -f DEVICE,STATE dev status 2>/dev/null | awk -F: -v d="$IFACE" '$1==d{print $2; exit}' || true)"

# Only guard when wlan0 is connected (or disconnected while an autoconnect Wi-Fi profile exists)
if [ "$STATE" = "connected" ]; then
  GW="$(ip -4 route show dev "$IFACE" default 2>/dev/null | awk '/default/{print $3; exit}' || true)"
  if [ -n "$GW" ]; then
    for attempt in 1 2 3; do
      if ping -I "$IFACE" -c 1 -W 3 "$GW" >/dev/null 2>&1; then
        exit 0
      fi
      sleep 2
    done
    # Some routers drop ICMP while still responding at layer 2. Only an
    # actively REACHABLE neighbor proves L2 health after the ping probes;
    # STALE/DELAY/PROBE/FAILED/INCOMPLETE must proceed to reconnect.
    if command -v arping >/dev/null 2>&1 && arping -I "$IFACE" -c 1 -w 3 "$GW" >/dev/null 2>&1; then
      exit 0
    fi
    NEIGH="$(ip -4 neigh show to "$GW" dev "$IFACE" 2>/dev/null || true)"
    if grep -Eq '(^|[[:space:]])REACHABLE([[:space:]]|$)' <<< "$NEIGH"; then
      exit 0
    fi
    ACTIVE_UUID="$(nmcli -t -f UUID,DEVICE con show --active 2>/dev/null | awk -F: -v d="$IFACE" '$2==d{print $1; exit}' || true)"
    echo "thinksmart-wifi-watchdog: gateway $GW unreachable on $IFACE (3 tries); healing ath10k_sdio link (uuid=${ACTIVE_UUID:-none})" >&2
    nmcli dev disconnect "$IFACE" >/dev/null 2>&1 || true
    sleep 2
    if [ -n "$ACTIVE_UUID" ]; then
      nmcli --wait 20 con up uuid "$ACTIVE_UUID" ifname "$IFACE" >/dev/null 2>&1 || true
    else
      nmcli --wait 20 dev connect "$IFACE" >/dev/null 2>&1 || true
    fi
  fi
elif [ "$STATE" = "disconnected" ]; then
  AUTO_UUID="$(nmcli -t -f UUID,TYPE,AUTOCONNECT con show 2>/dev/null | awk -F: '$2=="802-11-wireless" && $3=="yes"{print $1; exit}' || true)"
  if [ -n "$AUTO_UUID" ]; then
    echo "thinksmart-wifi-watchdog: $IFACE is disconnected; reconnecting an available saved network" >&2
    nmcli --wait 20 dev connect "$IFACE" >/dev/null 2>&1 || true
  fi
fi
