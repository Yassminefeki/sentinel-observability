#!/usr/bin/env bash
# Health check of the data node, run on Nour's PC from the repository root.
#   ./scripts/check-data-node.sh          status, ports, topics, data counts
#   ./scripts/check-data-node.sh peek     print one message from each topic
set -uo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a
DC="docker compose -f docker-compose.data.yml"
ok()   { printf '  \033[32mOK\033[0m   %s\n' "$1"; }
fail() { printf '  \033[31mFAIL\033[0m %s\n' "$1"; }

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

echo "Ports on ${BIND_IP}"
for p in 9092 27017 6379 7474 7687 9200; do
  if timeout 3 bash -c "</dev/tcp/${BIND_IP}/$p" 2>/dev/null; then ok "$p"; else fail "$p"; fi
done

echo "Kafka topics (end offsets)"
$DC exec -T -e KAFKA_HEAP_OPTS=-Xmx128m kafka /opt/kafka/bin/kafka-get-offsets.sh \
  --bootstrap-server kafka:29092 --topic-partitions 'otel\..*' 2>/dev/null || fail "kafka-get-offsets"

echo "Consumer lag"
$DC exec -T -e KAFKA_HEAP_OPTS=-Xmx128m kafka /opt/kafka/bin/kafka-consumer-groups.sh \
  --bootstrap-server kafka:29092 --describe --all-groups 2>/dev/null \
  | awk 'NR==1 || /sentinel-/ {print $1, $2, $3, $4, $5, $6}' | column -t

echo "MongoDB (sentinel)"
$DC exec -T mongodb mongosh --quiet -u "${MONGO_ROOT_USERNAME:-root}" -p "$MONGO_ROOT_PASSWORD" --authenticationDatabase admin sentinel --eval '
  for (const c of ["service_kpis","metric_windows","spans"]) print("  " + c + ": " + db[c].estimatedDocumentCount());
  const k = db.service_kpis.find().sort({window_start:-1}).limit(1).toArray()[0];
  print("  latest KPI window: " + (k ? k.window_start.toISOString() : "none"));'

echo "Redis"
$DC exec -T -e REDISCLI_AUTH="$REDIS_PASSWORD" redis sh -c \
  'echo "  services: $(redis-cli scard sentinel:services)  used_memory: $(redis-cli info memory | grep ^used_memory_human | cut -d: -f2)"; for k in $(redis-cli --scan --pattern "sentinel:heartbeat:*"); do echo "  $k"; done'

echo "Neo4j"
$DC exec -T neo4j cypher-shell -u neo4j -p "$NEO4J_PASSWORD" --format plain \
  'MATCH (s:Service) WITH count(s) AS services MATCH ()-[r:CALLS]->() RETURN services, count(r) AS call_edges' 2>/dev/null \
  | sed 's/^/  /'

echo "Elasticsearch"
curl -s "http://${BIND_IP}:9200/_cat/indices/sentinel-logs-*?h=index,docs.count,store.size" | sed 's/^/  /'

echo "Memory (docker stats)"
docker stats --no-stream --format 'table {{.Name}}\t{{.MemUsage}}\t{{.MemPerc}}' | grep -E 'NAME|sentinel-data'
