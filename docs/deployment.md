# Deployment: data node (Nour's PC)

## Once per machine

1. Tailscale up, machine named `nour-pc`, key expiry disabled; access rules from
   [infra/tailscale/acl.hujson](../infra/tailscale/acl.hujson).
2. `sudo ./scripts/host-prep.sh`: sets `vm.max_map_count=262144` (Elasticsearch) and makes
   Docker start after Tailscale (ports are bound to the Tailscale IP).
3. `cp .env.example .env`: set `NOUR_TS_IP`, `BIND_IP` (the same IP on Linux, `0.0.0.0` on
   Docker Desktop), passwords and `MONGO_ROOT_USERNAME`. The app node must use the same
   database usernames and passwords.

## Start, check, stop

```bash
docker compose -f docker-compose.data.yml up -d --build
./scripts/check-data-node.sh          # containers, ports, topic offsets, lag, counts, memory
./scripts/check-data-node.sh peek     # one raw message per topic
docker compose -f docker-compose.data.yml logs -f --since 5m metrics-consumer traces-consumer logs-consumer
docker compose -f docker-compose.data.yml stop    # keeps everything; `down` keeps the volumes too
```

Startup order (health checks): Kafka healthy → `kafka-init` creates the topics →
`db-users` applies access control (does nothing until it is configured) → each consumer
starts once its databases are healthy. First start: 1–2 minutes.

| Optional | Command |
|---|---|
| Kibana | `docker compose -f docker-compose.data.yml --profile kibana up -d kibana` → `http://<NOUR_TS_IP>:5601` |
| Benchmark API | `docker compose -f docker-compose.data.yml --profile bench up -d bench-api`, see [benchmarks.md](benchmarks.md) |
| Neo4j browser | `http://<NOUR_TS_IP>:7474`, user `neo4j` |

## Testing the data node

```bash
# 2 minutes of synthetic st-* traffic through the Tailscale address (tests the external listener)
docker compose -f docker-compose.data.yml run --rm --no-deps \
  -v "$PWD/scripts:/app/scripts:ro" -e KAFKA_BOOTSTRAP_SERVERS=$NOUR_TS_IP:9092 \
  --entrypoint python metrics-consumer scripts/send_test_telemetry.py --rounds 8
# ... and remove it
docker compose -f docker-compose.data.yml run --rm --no-deps \
  -v "$PWD/scripts:/app/scripts:ro" --entrypoint python metrics-consumer \
  scripts/send_test_telemetry.py --cleanup

# integration tests (send, wait, check all four databases, clean up): about 3 minutes
docker compose -f docker-compose.data.yml run --rm --no-deps -v "$PWD:/app" \
  -e SENTINEL_INTEGRATION=1 --entrypoint python metrics-consumer -m pytest -q tests/integration
```

## Sizing (measured with the demo in minimal mode, 3 Dec 2026)

| Data | Rate | Retention | Steady size |
|---|---|---|---|
| Spans (MongoDB) | ~2,700/min, ~4.5 MB/min uncompressed | 6 h (`SPAN_TTL_HOURS`) | ~1 M spans, ~1.6 GB before compression |
| Logs (Elasticsearch) | ~850/min, ~0.6 MB/min | 3 days (`LOG_RETENTION_DAYS`) | ~2.5 GB |
| KPI windows | 20 services × 2/min | 7 days | small |
| Kafka | | 6 h or 1 GB per partition | ≤ 9 GB worst case |

Memory: about 3.5 GB for all containers (Elasticsearch 1.6 GB, Neo4j 1 GB, Kafka 0.6 GB).

## Changing retention

Edit `.env`, then `docker compose -f docker-compose.data.yml up -d traces-consumer` (or
`metrics-consumer`): the consumer updates the TTL index on start (`collMod`), and MongoDB
removes expired documents within a minute.

## After a reboot

Tailscale starts first, then Docker restarts every container (`restart: unless-stopped`).
If ports are unreachable, Docker started before Tailscale: run `docker compose -f
docker-compose.data.yml up -d` again.

## Troubleshooting

| Symptom | Check |
|---|---|
| A consumer restarts in a loop | `docker compose … logs --tail 50 <consumer>`; a `PermissionError` on `/app/...` means file permissions: `find . -type f ! -name .env -exec chmod a+r {} +` and rebuild |
| Topic offsets do not move | collector side: `docker logs otel-collector` on the app node; from there `./scripts/check-from-app-node.sh` |
| Consumer lag keeps growing | `docker stats`: a consumer at its 256 MB limit, or MongoDB / Elasticsearch saturated |
| `kafka-init` fails | `docker compose … logs kafka-init` |
| Elasticsearch exits at start | `vm.max_map_count` (`./scripts/host-prep.sh`) or memory |
| Disk filling up | `./scripts/check-data-node.sh` (sizes), then lower `SPAN_TTL_HOURS` / `LOG_RETENTION_DAYS` |
