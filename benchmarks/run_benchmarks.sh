#!/usr/bin/env bash
# Run the E1-E5 database comparison with k6 ON THE DATA NODE (nour-pc), next to the
# databases, so the latencies measure the databases and not the Tailscale link (E6 measures
# the network path). Prerequisites: bench-api started and seeded, see docs/benchmarks.md.
#   bash benchmarks/run_benchmarks.sh                 # all experiments, 10/50/100 VUs, 60 s each
#   EXPS="e2 e3" LEVELS="10 50" DURATION=30s bash benchmarks/run_benchmarks.sh
#   RUN_ON=app bash benchmarks/run_benchmarks.sh      # k6 on the app node, over Tailscale
# Results: benchmarks/results/<exp>-<db>-<vus>vu.json, then: python -m benchmarks.report
set -euo pipefail
cd "$(dirname "$0")/.."
EXPS=${EXPS:-"e1 e2 e3 e4 e5"}
LEVELS=${LEVELS:-"10 50 100"}
DURATION=${DURATION:-60s}
PAUSE=${PAUSE:-15}
RUN_ON=${RUN_ON:-data}
env_value() { grep -E "^$1=" .env | cut -d= -f2 | cut -d' ' -f1; }

case $RUN_ON in
  data)
    BIND_IP=${BIND_IP:-$(env_value BIND_IP)}
    HEALTH_URL=${HEALTH_URL:-http://$BIND_IP:8090}
    BENCH_URL=${BENCH_URL:-http://bench-api:8090}   # inside the compose network
    K6=(docker compose -f docker-compose.data.yml --profile bench run --rm -T
        --user "$(id -u):$(id -g)" k6)
    ;;
  app)
    NOUR_TS_IP=${NOUR_TS_IP:-$(env_value NOUR_TS_IP)}
    BENCH_URL=${BENCH_URL:-http://$NOUR_TS_IP:8090}
    HEALTH_URL=$BENCH_URL
    K6=(docker compose -f docker-compose.app.yml --profile bench run --rm -T k6)
    ;;
  *) echo "RUN_ON must be data or app"; exit 1 ;;
esac

dbs_for() {
  case $1 in
    e1) echo "mongodb redis neo4j elasticsearch" ;;
    e2|e3) echo "redis mongodb" ;;
    e4) echo "neo4j mongodb" ;;
    e5) echo "elasticsearch mongodb" ;;
  esac
}

curl -fsS "$HEALTH_URL/health" >/dev/null || { echo "bench API not reachable at $HEALTH_URL"; exit 1; }
mkdir -p benchmarks/results
echo "k6 on the $RUN_ON node, bench API at $BENCH_URL"
for exp in $EXPS; do
  for db in $(dbs_for "$exp"); do
    for vus in $LEVELS; do
      out="/results/${exp}-${db}-${vus}vu.json"
      echo "== $exp $db $vus VUs ($DURATION)"
      "${K6[@]}" run --quiet \
        -e BENCH_URL="$BENCH_URL" -e EXP="$exp" -e DB="$db" -e VUS="$vus" -e DURATION="$DURATION" \
        --summary-export="$out" /scripts/db_bench.js | tail -n 25
      sleep "$PAUSE"   # let the database settle between runs
    done
  done
done
echo "done: python -m benchmarks.report   (or see docs/benchmarks.md)"
