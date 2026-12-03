# Access control (D9)

Week 1 runs with the admin accounts, Elasticsearch security off, and every port reachable
only through Tailscale (access rules + ports bound to the Tailscale IP; Kafka plaintext
because Tailscale already encrypts traffic between the PCs). Week 2 switches on
least-privilege access with the settings below. Everything is opt-in through `.env`: until
a username/password pair is set, nothing changes.

## Who can do what

| Component | User | Rights |
|---|---|---|
| MongoDB | `MONGO_INGEST_*` (consumers) | `readWrite` + `dbAdmin` on `sentinel` (dbAdmin for TTL index changes) |
| | `MONGO_APP_*` (detector, analyzer, dashboard, scenarios) | role `sentinel_app`: read all of `sentinel`; insert / update only `incidents`, `experiments`, `audit` |
| | `MONGO_READONLY_*` (natural-language query page) | `read` on `sentinel` |
| | root (`MONGO_ROOT_*`) | administration, bench API, `db-users` only |
| Redis | `REDIS_INGEST_*` | `sentinel:*` keys: read and write; publish on `sentinel:*`; no dangerous commands |
| | `REDIS_APP_*` | read `sentinel:*`; `SET`/`EXPIRE`/`DEL` on `incident:*` (dedup locks); subscribe to `sentinel:*` |
| | `default` (`REDIS_PASSWORD`) | administration |
| Elasticsearch | `ES_INGEST_*` | write and manage `sentinel-logs-*`, manage index templates |
| | `ES_APP_*` | read `sentinel-logs-*` |
| | `elastic` (`ELASTIC_PASSWORD`) | administration; `kibana_system` for Kibana |
| Neo4j | `neo4j` | Community edition: one user, no roles (see limitations) |

Verified for Redis against a real server: the ingest user cannot touch keys outside
`sentinel:*` or run `FLUSHALL`; the app user cannot write KPIs or run `CONFIG`.

## Switching it on (both PCs, same values)

1. Choose passwords and fill the "Access control" block of `.env` on **both** PCs:
   all `*_INGEST_*` and `*_APP_*` pairs, `MONGO_READONLY_*`, `ES_SECURITY_ENABLED=true`,
   `ELASTIC_PASSWORD`, `KIBANA_SYSTEM_PASSWORD`.
2. Data node:
   ```bash
   docker compose -f docker-compose.data.yml up -d          # recreates redis, elasticsearch, consumers
   docker compose -f docker-compose.data.yml logs db-users  # "created" / "put" lines
   docker compose -f docker-compose.data.yml run --rm --no-deps --entrypoint python db-users \
     -m storage.access_control --check
   ```
   `db-users` runs at every `up` and is idempotent (it updates passwords and roles).
3. App node `.env`: point the clients at the app users:
   ```
   MONGODB_URI=mongodb://<MONGO_APP_USERNAME>:<MONGO_APP_PASSWORD>@<NOUR_TS_IP>:27017/?authSource=admin
   REDIS_URL=redis://<REDIS_APP_USERNAME>:<REDIS_APP_PASSWORD>@<NOUR_TS_IP>:6379/0
   ELASTICSEARCH_USERNAME=<ES_APP_USERNAME>
   ELASTICSEARCH_PASSWORD=<ES_APP_PASSWORD>
   ```
   then `docker compose -f docker-compose.app.yml up -d`.
4. Check: `./scripts/check-data-node.sh` (consumers running, lag 0) and the dashboard.

To switch back, empty the variables and run `up -d` again on both PCs.

## Audit

- Every incident change (`update_incident`: status, actions approved or rejected) is
  written to the MongoDB `audit` collection with the actor, time and changed fields
  (30-day TTL). Pass `actor="operator"` (or the operator's name) from the dashboard.
- Redis: `ACL LOG` lists denied commands (`redis-cli ACL LOG 20` as the admin user).
- Elasticsearch and MongoDB audit logs are paid features (Elastic Gold, MongoDB
  Enterprise); the application-level audit above covers the operator actions instead.

## Limitations (state them in the report)

- **Neo4j Community** has no role-based access control: the consumers and the app share
  the `neo4j` user. Mitigation: Neo4j is reachable only from the two PCs through
  Tailscale, and the app's Cypher queries are fixed in `storage/neo4j_store.py` (no
  user-supplied Cypher).
- Kafka has no authentication (plaintext listener); it is reachable only through
  Tailscale and only from Yesmine's PC (access rules).
- No TLS on the database ports: Tailscale (WireGuard) encrypts all traffic between the PCs.
