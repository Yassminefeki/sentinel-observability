#!/usr/bin/env bash
# Health check of the data node, run on Nour's PC from the repository root.
#   ./scripts/check-data-node.sh          status, ports, topics, lag, data counts, memory
#   ./scripts/check-data-node.sh peek     print one message from each topic
# Ends with "RESULT: OK" (exit 0) or "RESULT: <n> problem(s)" (exit 1).
# LAG_MAX (default 1000): consumer lag per group above which the check fails.
set -uo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a
DC="docker compose -f docker-compose.data.yml"
LAG_MAX=${LAG_MAX:-1000}
PROBLEMS=0
ok()   { printf '  \033[32mOK\033[0m   %s\n' "$1"; }
fail() { printf '  \033[31mFAIL\033[0m %s\n' "$1"; PROBLEMS=$((PROBLEMS + 1)); }
warn() { printf '  \033[33mWARN\033[0m %s\n' "$1"; }
# Elasticsearch login once security is on (ES_SECURITY_ENABLED=true)
ES_AUTH=()
[ "${ES_SECURITY_ENABLED:-false}" = "true" ] && ES_AUTH=(-u "elastic:${ELASTIC_PASSWORD:-}")

if [ "${1:-}" = "peek" ]; then
  for t in otel.metrics otel.traces otel.logs; do
    echo "== $t"
    $DC exec -T -e KAFKA_HEAP_OPTS=-Xmx128m kafka /opt/kafka/bin/kafka-console-consumer.sh \
      --bootstrap-server kafka:29092 --topic "$t" --max-messages 1 --timeout-ms 20000 2>/dev/null | cut -c1-600
    echo
  done
  exit 0
fi

echo "Containers"
$DC ps --format 'table {{.Service}}\t{{.State}}\t{{.Status}}'
pending=$($DC ps -a --format '{{.Service}} {{.State}} {{.Health}}' 2>/dev/null | bash ./scripts/data-node.sh _not_ready)
if [ -z "$pending" ]; then ok "all core services running and healthy"; else
  while read -r line; do fail "service $line"; done <<< "$pending"; fi

echo "Ports on ${BIND_IP}"
for p in 9092 27017 6379 7474 7687 9200; do
  if timeout 3 bash -c "</dev/tcp/${BIND_IP}/$p" 2>/dev/null; then ok "$p"; else fail "$p"; fi
done

echo "Kafka topics (end offsets)"
$DC exec -T -e KAFKA_HEAP_OPTS=-Xmx128m kafka /opt/kafka/bin/kafka-get-offsets.sh \
  --bootstrap-server kafka:29092 --topic-partitions 'otel\..*' 2>/dev/null || fail "kafka-get-offsets"

echo "Consumer lag"
groups=$($DC exec -T -e KAFKA_HEAP_OPTS=-Xmx128m kafka /opt/kafka/bin/kafka-consumer-groups.sh \
  --bootstrap-server kafka:29092 --describe --all-groups 2>/dev/null)
echo "$groups" | awk 'NR==1 || /sentinel-/ {print $1, $2, $3, $4, $5, $6}' | column -t
for g in sentinel-metrics sentinel-traces sentinel-logs; do
  lag=$(echo "$groups" | awk -v g="$g" '$1 == g && $6 ~ /^[0-9]+$/ {s += $6} END {print s + 0}')
  seen=$(echo "$groups" | awk -v g="$g" '$1 == g' | wc -l)
  if [ "$seen" -eq 0 ]; then fail "$g: consumer group not found"
  elif [ "$lag" -gt "$LAG_MAX" ]; then fail "$g: lag $lag > $LAG_MAX"
  else ok "$g: lag $lag"; fi
done

echo "MongoDB (sentinel)"
$DC exec -T mongodb mongosh --quiet -u "${MONGO_ROOT_USERNAME:-root}" -p "$MONGO_ROOT_PASSWORD" --authenticationDatabase admin sentinel --eval '
  for (const c of ["service_kpis","metric_windows","spans"]) print("  " + c + ": " + db[c].estimatedDocumentCount());
  const k = db.service_kpis.find().sort({window_start:-1}).limit(1).toArray()[0];
  print("  latest KPI window: " + (k ? k.window_start.toISOString() : "none"));'

echo "Redis"
$DC exec -T -e REDISCLI_AUTH="$REDIS_PASSWORD" redis sh -c \
  'echo "  services: $(redis-cli scard sentinel:services)  used_memory: $(redis-cli info memory | grep ^used_memory_human | cut -d: -f2)"'
beats=$($DC exec -T -e REDISCLI_AUTH="$REDIS_PASSWORD" redis redis-cli --scan --pattern 'sentinel:heartbeat:*' 2>/dev/null)
for c in metrics-consumer traces-consumer logs-consumer; do
  if echo "$beats" | grep -q "heartbeat:$c\$"; then ok "heartbeat $c"
  else fail "heartbeat $c missing (consumer down for > 120 s, or started < 60 s ago)"; fi
done

echo "Neo4j"
$DC exec -T neo4j cypher-shell -u neo4j -p "$NEO4J_PASSWORD" --format plain \
  'MATCH (s:Service) WITH count(s) AS services MATCH ()-[r:CALLS]->() RETURN services, count(r) AS call_edges' 2>/dev/null \
  | sed 's/^/  /'

echo "Elasticsearch"
es=$(curl -s "${ES_AUTH[@]}" "http://${BIND_IP}:9200/_cat/indices/sentinel-logs-*?h=index,docs.count,store.size")
if [ -n "$es" ]; then echo "$es" | sed 's/^/  /'; else warn "no sentinel-logs index yet (or Elasticsearch unreachable)"; fi

echo "Memory (docker stats)"
docker stats --no-stream --format 'table {{.Name}}\t{{.MemUsage}}\t{{.MemPerc}}' | grep -E 'NAME|sentinel-data'

echo
if [ "$PROBLEMS" -eq 0 ]; then printf '\033[32mRESULT: OK\033[0m\n'; exit 0; fi
printf '\033[31mRESULT: %d problem(s)\033[0m\n' "$PROBLEMS"; exit 1
