#!/usr/bin/env bash
# One-time preparation of Nour's PC (Linux). Run with: sudo ./scripts/host-prep.sh
set -euo pipefail

# Elasticsearch needs vm.max_map_count >= 262144
sysctl -w vm.max_map_count=262144
grep -q '^vm.max_map_count' /etc/sysctl.conf \
  && sed -i 's/^vm.max_map_count.*/vm.max_map_count=262144/' /etc/sysctl.conf \
  || echo 'vm.max_map_count=262144' >> /etc/sysctl.conf

# Ports are bound to the Tailscale IP, so Docker must start after Tailscale.
if command -v systemctl >/dev/null && systemctl list-unit-files | grep -q '^tailscaled'; then
  mkdir -p /etc/systemd/system/docker.service.d
  cat > /etc/systemd/system/docker.service.d/after-tailscale.conf <<'EOF'
[Unit]
After=tailscaled.service
Wants=tailscaled.service
EOF
  systemctl daemon-reload
  echo "docker.service now starts after tailscaled.service"
fi

echo "Tailscale IP: $(tailscale ip -4 2>/dev/null || echo 'tailscale not running')"
