#!/usr/bin/env bash
# Run the E1-E5 database comparison from the app node (Yesmine's PC), where k6 runs.
# Prerequisites (data node): bench-api started and seeded, see docs/benchmarks.md.
#   ./benchmarks/run_benchmarks.sh                 # all experiments, 10/50/100 VUs, 60 s each
#   EXPS="e2 e3" LEVELS="10 50" DURATION=30s ./benchmarks/run_benchmarks.sh
# Results: benchmarks/results/<exp>-<db>-<vus>vu.json, then: python -m benchmarks.report
set -euo pipefail
cd "$(dirname "$0")/.."
EXPS=${EXPS:-"e1 e2 e3 e4 e5"}
LEVELS=${LEVELS:-"10 50 100"}
DURATION=${DURATION:-60s}
PAUSE=${PAUSE:-15}
NOUR_TS_IP=${NOUR_TS_IP:-$(grep -E '^NOUR_TS_IP=' .env | cut -d= -f2 | cut -d' ' -f1)}
BENCH_URL=${BENCH_URL:-http://$NOUR_TS_IP:8090}

dbs_for() {
  case $1 in
    e1) echo "mongodb redis neo4j elasticsearch" ;;
    e2|e3) echo "redis mongodb" ;;
    e4) echo "neo4j mongodb" ;;
    e5) echo "elasticsearch mongodb" ;;
  esac
}

curl -fsS "$BENCH_URL/health" >/dev/null || { echo "bench API not reachable at $BENCH_URL"; exit 1; }
mkdir -p benchmarks/results
for exp in $EXPS; do
  for db in $(dbs_for "$exp"); do
    for vus in $LEVELS; do
      out="/results/${exp}-${db}-${vus}vu.json"
      echo "== $exp $db $vus VUs ($DURATION)"
      docker compose -f docker-compose.app.yml --profile bench run --rm -T k6 run --quiet \
        -e BENCH_URL="$BENCH_URL" -e EXP="$exp" -e DB="$db" -e VUS="$vus" -e DURATION="$DURATION" \
        --summary-export="$out" /scripts/db_bench.js | tail -n 25
      sleep "$PAUSE"   # let the database settle between runs
    done
  done
done
echo "done: python -m benchmarks.report   (or see docs/benchmarks.md)"
