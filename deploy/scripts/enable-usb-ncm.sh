#!/usr/bin/env bash
# Configures ThinkSmart View (CD-18781Y) USB gadget `g1` to use macOS-native CDC NCM
# (falling back to CDC ECM) on 172.16.42.1/24 and installs a systemd service so it
# survives reboots.
set -euo pipefail

cat <<'EOF' | sudo tee /usr/local/sbin/thinksmart-usb-ncm.sh >/dev/null
#!/usr/bin/env bash
set -euo pipefail

UDC="$(ls /sys/class/udc | head -n 1 || true)"
[ -n "$UDC" ] || { echo "No UDC found in /sys/class/udc" >&2; exit 1; }

G="/sys/kernel/config/usb_gadget/g1"
mkdir -p "$G"
cd "$G"

# Unbind existing gadget (e.g. RNDIS) before reconfiguring
if [ -f UDC ] && [ -n "$(cat UDC 2>/dev/null || true)" ]; then
  echo "" > UDC || true
  sleep 0.3
fi

# Clean old config symlinks (e.g. rndis.usb0)
mkdir -p configs/c.1
for link in configs/c.1/*; do
  [ -L "$link" ] && rm -f "$link"
done

# Ensure basic USB descriptors exist
[ -f idVendor ] && echo 0x1d6b > idVendor || true
[ -f idProduct ] && echo 0x0104 > idProduct || true
mkdir -p strings/0x409 configs/c.1/strings/0x409
echo "ThinkSmart" > strings/0x409/manufacturer || true
echo "ThinkSmart USB NCM" > strings/0x409/product || true
echo "CDC NCM" > configs/c.1/strings/0x409/configuration || true

# Prefer CDC ECM (most reliable carrier handshake on Apple Silicon macOS); fallback to CDC NCM
FUNC=""
if mkdir -p functions/ecm.usb0 2>/dev/null; then
  FUNC="ecm.usb0"
elif mkdir -p functions/ncm.usb0 2>/dev/null; then
  FUNC="ncm.usb0"
else
  echo "Kernel supports neither ecm.usb0 nor ncm.usb0" >&2
  exit 1
fi

ln -sf "$G/functions/$FUNC" "$G/configs/c.1/$FUNC"
echo "$UDC" > UDC

# Wait for usb0 interface and assign static IP 172.16.42.1/24
for _ in $(seq 1 20); do
  ip link show usb0 >/dev/null 2>&1 && break
  sleep 0.2
done
ip addr flush dev usb0 2>/dev/null || true
ip addr add 172.16.42.1/24 dev usb0
ip link set usb0 up
echo "USB gadget ready: $FUNC on $UDC (usb0 = 172.16.42.1/24)"
EOF

sudo chmod +x /usr/local/sbin/thinksmart-usb-ncm.sh

cat <<'EOF' | sudo tee /etc/systemd/system/thinksmart-usb-ncm.service >/dev/null
[Unit]
Description=ThinkSmart View USB CDC NCM Network Gadget (172.16.42.1)
After=sys-kernel-config.mount local-fs.target
Wants=sys-kernel-config.mount

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/sbin/thinksmart-usb-ncm.sh

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now thinksmart-usb-ncm.service
sudo systemctl enable --now ssh
ip -br a show usb0
