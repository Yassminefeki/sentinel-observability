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
| | `REDIS_APP_*` | **read-only** on `sentinel:*`, publish/subscribe on `sentinel:*`; writes only through two selectors: `(~incident:* +get +exists +ttl +set +expire +del)` for the detector's dedup locks and `(~sentinel:notifications +lpush +ltrim +expire)` for the action engine's notifications |
| | `default` (`REDIS_PASSWORD`) | administration |
| Elasticsearch | `ES_INGEST_*` | write and manage `sentinel-logs-*`, manage index templates |
| | `ES_APP_*` | read `sentinel-logs-*` |
| | `elastic` (`ELASTIC_PASSWORD`) | administration; `kibana_system` for Kibana |
| Neo4j | `neo4j` | Community edition: one user, no roles (see limitations) |

Verified against a real Redis 7 server (3 Dec): every operation of the app code is allowed
(dedup lock, KPI and heartbeat reads, the action engine's `MULTI` + `LPUSH` / `LTRIM` /
`EXPIRE` / `PUBLISH` on `sentinel:notifications`, the dashboard's `LRANGE` / `LLEN`), and the
app user is denied `DEL`, `EXPIRE`, `SET`, `HSET` or `LPUSH` on any other key, `FLUSHALL`,
`FLUSHDB`, `CONFIG`, `KEYS`, `ACL`, `SHUTDOWN`, `DEBUG`. The ingest user cannot write
`incident:*` or keys outside `sentinel:*`, nor run admin commands.

## Switching it on

**This restarts the data node** (Redis, Elasticsearch, Kibana, the consumers) and, from that
moment, the app node can no longer connect until it has the new credentials: agree on a time
with Yesmine first.

1. Data node, generate the credentials (fills only empty variables, keeps a private backup
   `.env.before-security`, never prints a value):
   ```bash
   python3 scripts/credentials.py status
   python3 scripts/credentials.py generate
   ```
2. Restart with security on and check:
   ```bash
   ./scripts/data-node.sh up                     # ends with RESULT: OK
   docker compose -f docker-compose.data.yml logs db-users          # "created" / "put" lines
   docker compose -f docker-compose.data.yml run --rm --no-deps --entrypoint python db-users \
     -m storage.access_control --check                              # every user "exists"
   docker compose -f docker-compose.data.yml run --rm --no-deps -v "$PWD:/app" \
     -e SENTINEL_SECURITY=1 --entrypoint python metrics-consumer \
     -m pytest -q tests/integration                                 # data + permission tests
   ```
3. Hand the app credentials to Yesmine once, inside the Tailscale tunnel (WireGuard-encrypted;
   never Git, PRs or chat). Taildrop cannot be used: it only works between devices of the same
   Tailscale account, and `yesmine-pc` belongs to hers. The file goes over port 8090, which her
   PC may reach; stop the benchmark API first so the port is free:
   ```bash
   python3 scripts/credentials.py app-file
   docker compose -f docker-compose.data.yml --profile bench stop bench-api
   nc -l -N <NOUR_TS_IP> 8090 < sentinel-app-credentials.env   # Nour: serves one connection, exits
   nc <NOUR_TS_IP> 8090 > sentinel-app-credentials.env         # Yesmine, while Nour's waits
   chmod 600 sentinel-app-credentials.env                      # Yesmine
   shred -u sentinel-app-credentials.env                       # Nour, once she confirms
   ```
   (`sudo apt install netcat-openbsd` if `nc` is missing.) Fallback if port 8090 is not
   reachable: encrypt the file with `gpg --symmetric sentinel-app-credentials.env`, send the
   `.gpg` file by any channel, and give her the passphrase by phone or in person.
4. App node: Yesmine merges the file into her `.env` (table below), runs
   `docker compose -f docker-compose.app.yml up -d`, checks the dashboard and the analyzer
   logs, then deletes the file.

### Variables Yesmine must set on the app node

| Variable | Value | Used by |
|---|---|---|
| `MONGODB_URI` | `mongodb://sentinel_app:<pw>@100.66.211.28:27017/?authSource=admin` | detector, analyzer, dashboard, scenarios, evaluation |
| `MONGODB_READONLY_URI` | `mongodb://sentinel_readonly:<pw>@…` | "Ask a question" page (must never write) |
| `REDIS_URL` | `redis://sentinel_app:<pw>@100.66.211.28:6379/0` | detector, dashboard, action engine |
| `ELASTICSEARCH_URL` | `http://100.66.211.28:9200` | analyzer, dashboard |
| `ELASTICSEARCH_USERNAME`, `ELASTICSEARCH_PASSWORD` | `sentinel_app`, `<pw>` | analyzer, dashboard (`storage/elastic.py` logs in when both are set) |
| `NEO4J_URI`, `NEO4J_USER`, `NEO4J_PASSWORD` | `bolt://100.66.211.28:7687`, `neo4j`, `<pw>` | analyzer, dashboard (unchanged: Community has one user) |

She does not need any admin password (`MONGO_ROOT_*`, `REDIS_PASSWORD`, `ELASTIC_PASSWORD`)
nor any `*_INGEST_*` value. `MONGODB_READONLY_URI` is new: her "Ask a question" page should
read it instead of `MONGODB_URI`.

To switch back: restore `.env.before-security` on the data node (`cp .env.before-security .env`)
and the old `.env` on the app node, then `up -d` on both.

### Permission tests (Gate G1)

`tests/integration/test_security.py` (run in step 2) proves, without writing anything:

- MongoDB: `sentinel_readonly` reads but cannot insert, update or delete; `sentinel_app` writes
  only `incidents`, `experiments`, `audit` (and cannot delete); `sentinel_ingest` cannot read
  the `admin` database.
- Redis (`ACL DRYRUN`): the app user's allowed and denied commands listed above; the ingest
  user cannot touch `incident:*`; a wrong password is rejected.
- Elasticsearch: anonymous requests are refused; `sentinel_app` can search but not write or
  delete; `sentinel_ingest` writes only `sentinel-logs-*` and cannot manage security.

The remaining G1 items are on the app side: "viewer cannot approve" (dashboard) and "`audit`
filled" after an approval.

## Wrong or missing credentials on the app node

At start-up the detector checks MongoDB and Redis, and the analyzer checks MongoDB and Redis
(required) plus Neo4j and Elasticsearch (evidence only); `common/connectivity.py`. Each
problem is one log line naming the database, the user and the `.env` variable to fix,
without the password, for example:

```
MongoDB: authentication failed for user 'sentinel_app': wrong user name or password. Check MONGODB_URI in .env.
```

A credentials or permission problem with a required database stops the service (exit code
78) instead of logging a traceback every cycle; an unreachable database only warns and the
service keeps retrying. The dashboard shows the same messages as red banners.

## Dashboard roles

The dashboard is **read-only** for everyone by default (viewer): no Approve, Reject or
Mark resolved buttons. Operators sign in from the sidebar with their name and the shared
`OPERATOR_PASSWORD` from the app node's `.env`; when the variable is empty, the login is
disabled and the dashboard stays read-only. Five wrong passwords lock the login for 30 s.

Every operator decision goes through `decide_action` (one atomic update of that action) or
`update_incident`, with actor `operator:<name>`, so the `audit` collection records who
approved, rejected or resolved what. Code: `dashboard/auth.py`; tests:
`tests/unit/test_dashboard_auth.py` (viewer refused, lockout, two operators at once).

Limits: one shared operator password, no per-user accounts; the session ends when the
browser tab is closed or the dashboard restarts.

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
