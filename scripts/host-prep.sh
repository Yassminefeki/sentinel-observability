#!/usr/bin/env bash
# One-time preparation of the data node (Linux). Run with: sudo ./scripts/host-prep.sh
# Idempotent: safe to run again. What it does:
#   1. kernel settings: vm.max_map_count (Elasticsearch) and net.ipv4.ip_nonlocal_bind, so
#      Docker can bind ports to the Tailscale IP even before tailscale0 has its address
#   2. Docker, containerd and Tailscale start at boot
#   3. Docker starts after Tailscale and waits up to 60 s for the Tailscale IP
# Steps it cannot do for you (sleep, lid, key expiry) are printed at the end.
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "run with sudo"; exit 1; }

cat > /etc/sysctl.d/99-sentinel.conf <<'CONF'
# Sentinel data node
vm.max_map_count=262144
net.ipv4.ip_nonlocal_bind=1
CONF
sysctl -q -p /etc/sysctl.d/99-sentinel.conf
# older installs wrote this line to /etc/sysctl.conf: harmless, the drop-in wins
echo "kernel: vm.max_map_count=$(sysctl -n vm.max_map_count) net.ipv4.ip_nonlocal_bind=$(sysctl -n net.ipv4.ip_nonlocal_bind)"

if command -v systemctl >/dev/null; then
  for unit in containerd docker tailscaled; do
    if systemctl list-unit-files "$unit.service" | grep -q "^$unit.service"; then
      systemctl enable "$unit.service" >/dev/null 2>&1 && echo "boot: $unit enabled"
    fi
  done
  if systemctl list-unit-files tailscaled.service | grep -q '^tailscaled.service'; then
    mkdir -p /etc/systemd/system/docker.service.d
    cat > /etc/systemd/system/docker.service.d/after-tailscale.conf <<'UNIT'
[Unit]
After=tailscaled.service network-online.target
Wants=tailscaled.service network-online.target

[Service]
# wait (max 60 s) until Tailscale has an IPv4 address; never block Docker for longer
ExecStartPre=/bin/sh -c 'for i in $(seq 60); do tailscale ip -4 >/dev/null 2>&1 && exit 0; sleep 1; done; exit 0'
UNIT
    systemctl daemon-reload
    echo "boot: docker.service starts after tailscaled and waits for the Tailscale IP"
  fi
fi

echo "Tailscale IP: $(tailscale ip -4 2>/dev/null | head -1 || echo 'tailscale not running')"
cat <<'TODO'

Do these yourself (once):
  - Never sleep on AC power: Settings > Power > "Automatic Suspend" off (plugged in), or
      sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
  - Lid closed on AC: in /etc/systemd/logind.conf set HandleLidSwitchExternalPower=ignore,
      then: sudo systemctl restart systemd-logind
  - Tailscale admin console > Machines > nour-pc > "..." > Disable key expiry
  - Optional, BIOS/UEFI: "Restore on AC power loss" = Power On
Then run the reboot test in docs/deployment.md.
TODO
