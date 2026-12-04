# Comparative study: benchmarks E1–E6 (D10–D12)

## What is compared

| Exp. | Question | Operation | Databases |
|---|---|---|---|
| E1 | Which store ingests one KPI document fastest? | write one document | MongoDB, Redis, Neo4j, Elasticsearch |
| E2 | Where should the current state live? | latest KPI of one service | Redis (hash) vs MongoDB (indexed find, sort, limit 1) |
| E3 | Where should the detector read its baseline? | last 120 windows of one service | Redis (list range) vs MongoDB (indexed range) |
| E4 | Graph traversal | all services upstream of a node within 3 hops | Neo4j (variable-length path) vs MongoDB (`$graphLookup`) |
| E5 | Log search | full-text search, all terms must match | Elasticsearch (`match`, `and`) vs MongoDB (`$text`) |
| E6 | Does the pipeline keep up? | demo load at 10 / 50 / 100 users | whole pipeline: consumer lag, data freshness |

Data sets (seeded by the benchmark API, seed 42, identical in every database): 50 services ×
240 KPI windows (12,000 documents); a layered call graph (6 layers × 40 slots, 3 calls per
node, 600 edges, 238 nodes with seed 42); 50,000 log lines built from a 50-word vocabulary with five rare
words in 1 % of lines.

## Method

- The benchmark API (`benchmarks/bench_api.py`) runs on the data node next to the
  databases; k6 runs on the app node and calls it through Tailscale. API, network path and
  payloads are the same for every database, so differences come from the database. Every
  result includes the same Tailscale round trip (about 1–3 ms on a direct link): state it in
  the report and compare databases, not absolute values.
- Each (experiment, database) pair runs at 10, 50 and 100 virtual users for 60 s, with a
  15 s pause between runs. Metrics: throughput (requests/s), median, p95 and p99 latency,
  error rate.
- Clean conditions: stop the demo on the app node during E1–E5 (`make stop` in the demo
  folder) so it does not compete for the network or the databases; stop Kibana; keep the
  ingestion consumers running (they idle without demo traffic).
- `/setup` checks that both databases return the same result for E4 and the same hit
  count for E5 before you start; if a check is false, stop and fix it.

## Running

Data node:
```bash
docker compose -f docker-compose.data.yml --profile bench up -d bench-api
curl -X POST http://$NOUR_TS_IP:8090/setup     # ~1 min; prints sizes and the two checks
```

Data node, same PC, with Yesmine's demo **stopped**. k6 runs next to the databases, so the
latencies measure the databases and not the Tailscale link (E6 measures that path). k6 shares
the CPU with them: note `docker stats --no-stream` at each level.
```bash
bash benchmarks/run_benchmarks.sh                       # E1-E5: 36 runs of 60 s + 15 s pause, ~45 min
EXPS="e4" LEVELS="10" DURATION=30s bash benchmarks/run_benchmarks.sh   # a quick subset
RUN_ON=app bash benchmarks/run_benchmarks.sh            # from the app node instead (adds the RTT)
```

E6 (with the demo running):
```bash
# data node: record lag and freshness for 20 minutes
docker compose -f docker-compose.data.yml run --rm --no-deps \
  -v "$PWD/benchmarks:/app/benchmarks" --entrypoint python metrics-consumer \
  -m benchmarks.pipeline_monitor --minutes 20
# app node, at the same time: 10 -> 50 -> 100 users, 5 min each
docker compose -f docker-compose.app.yml --profile bench run --rm k6 run \
  -e DEMO_URL=http://$YESMINE_TS_IP:8080 --summary-export=/results/e6-demo.json /scripts/e6_pipeline.js
```
Also run `docker stats --no-stream` on the data node at each level and note the numbers.

Report (copy the E6 monitor CSV from the data node into `benchmarks/results/` first):
```bash
python -m benchmarks.report --out docs/benchmark-results.md
```

Clean up: `curl -X POST http://$NOUR_TS_IP:8090/reset`, then
`docker compose -f docker-compose.data.yml --profile bench stop bench-api`.

## Reading the results

- E2/E3 should favour Redis (memory, O(1) hash / O(N) list range) but MongoDB with the
  right index stays close at low load: the question is whether a second store is worth it.
- E4 shows the cost of `$graphLookup` as depth and fan-out grow; repeat with `DEPTH=5`.
- E5 compares an inverted index with BM25 against MongoDB's text index on the same corpus.
- E6 passes if consumer lag returns to 0 within a minute at each level and KPI freshness
  stays under about 60 s (one 30 s window + 20 s grace).
