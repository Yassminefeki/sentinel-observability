#!/usr/bin/env bash
# Run on Yesmine's PC (D2 checkpoint): every port of the data node must be reachable,
# from the host and from inside a container.
set -uo pipefail
NOUR_TS_IP="${NOUR_TS_IP:-$(grep -E '^NOUR_TS_IP=' .env 2>/dev/null | cut -d= -f2 | cut -d' ' -f1)}"
[ -n "$NOUR_TS_IP" ] || { echo "set NOUR_TS_IP"; exit 1; }
echo "tailscale: $(tailscale ping -c 1 "$NOUR_TS_IP" 2>&1 | tail -1)"
for p in 9092 27017 6379 7474 7687 9200; do
  host=$(timeout 3 bash -c "</dev/tcp/$NOUR_TS_IP/$p" 2>/dev/null && echo open || echo CLOSED)
  ctr=$(docker run --rm busybox nc -z -w 3 "$NOUR_TS_IP" "$p" >/dev/null 2>&1 && echo open || echo CLOSED)
  printf '%-6s host:%-7s container:%s\n' "$p" "$host" "$ctr"
done
