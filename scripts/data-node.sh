#!/usr/bin/env bash
# One command to start and verify the data node (run from anywhere, on Nour's PC).
#   ./scripts/data-node.sh up       preflight checks, start, wait until healthy, full check
#   ./scripts/data-node.sh verify   full check (scripts/check-data-node.sh), exit 1 on problems
#   ./scripts/data-node.sh status   one line per core service
#   ./scripts/data-node.sh stop     stop every container (volumes and data are kept)
# Kibana and the benchmark API are not started here (profiles kibana / bench).
set -uo pipefail
cd "$(dirname "$0")/.."
DC="docker compose -f docker-compose.data.yml"
CORE="kafka mongodb redis neo4j elasticsearch metrics-consumer traces-consumer logs-consumer"
WAIT_S=${WAIT_S:-240}

die() { printf '\033[31mERROR\033[0m %s\n' "$1" >&2; exit 1; }

# stdin: "<service> <state> <health>" lines (health empty without a health check).
# Prints the core services that are not ready; exit 0 when all are ready.
not_ready() {
  awk -v core="$CORE" '
    BEGIN { n = split(core, want, " ") }
    { state[$1] = $2; health[$1] = $3 }
    END {
      bad = 0
      for (i = 1; i <= n; i++) {
        s = want[i]
        if (!(s in state)) { print s " (missing)"; bad++ }
        else if (state[s] != "running") { print s " (" state[s] ")"; bad++ }
        else if (health[s] != "" && health[s] != "healthy") { print s " (" health[s] ")"; bad++ }
      }
      exit bad > 0
    }'
}

service_lines() { $DC ps -a --format '{{.Service}} {{.State}} {{.Health}}' 2>/dev/null; }

preflight() {
  [ -f .env ] || die ".env missing: cp .env.example .env and fill it in"
  set -a; . ./.env; set +a
  docker info >/dev/null 2>&1 || die "Docker is not running (sudo systemctl start docker)"
  if [ "${BIND_IP:-}" != "0.0.0.0" ]; then
    ts_ip=$(tailscale ip -4 2>/dev/null | head -1)
    [ -n "$ts_ip" ] || die "Tailscale has no IP (sudo tailscale up)"
    [ "$ts_ip" = "${BIND_IP:-}" ] || die "BIND_IP=${BIND_IP:-unset} but the Tailscale IP is $ts_ip"
  fi
  [ "$(sysctl -n vm.max_map_count 2>/dev/null || echo 0)" -ge 262144 ] \
    || die "vm.max_map_count too low for Elasticsearch: sudo ./scripts/host-prep.sh"
  free_gb=$(df -Pk "$(docker info -f '{{.DockerRootDir}}' 2>/dev/null || echo /)" | awk 'NR==2 {print int($4/1048576)}')
  [ "${free_gb:-0}" -ge 10 ] || echo "WARNING: only ${free_gb} GB free for Docker data"
  echo "preflight OK (Tailscale ${BIND_IP}, ${free_gb} GB free)"
}

wait_ready() {
  local start=$SECONDS pending
  while :; do
    pending=$(service_lines | not_ready) && { echo "all core services ready ($((SECONDS - start)) s)"; return 0; }
    if [ $((SECONDS - start)) -ge "$WAIT_S" ]; then
      echo "not ready after ${WAIT_S} s:"; echo "$pending" | sed 's/^/  /'
      echo "see: $DC logs --tail 50 <service>"; return 1
    fi
    printf '  waiting (%3d s): %s\n' $((SECONDS - start)) "$(echo "$pending" | tr '\n' ' ')"
    sleep 5
  done
}

case "${1:-}" in
  up)
    preflight
    $DC up -d || die "docker compose up failed"
    wait_ready || exit 1
    exec bash ./scripts/check-data-node.sh ;;
  verify) exec bash ./scripts/check-data-node.sh ;;
  status) service_lines | grep -E "^($(echo "$CORE" | tr ' ' '|')) " ; service_lines | not_ready >/dev/null && echo "all core services ready" ;;
  stop)   $DC --profile kibana --profile bench stop ;;
  _not_ready) not_ready ;;   # used by the unit tests
  *) sed -n '2,7p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
