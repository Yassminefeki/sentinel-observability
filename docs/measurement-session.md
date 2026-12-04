# Measurement session runbook (about 5 h, one morning)

Commands for each step of the session, in order. Results feed `docs/evaluation.md`
(chapter 05) and the comparative study (E6). Record the start and end time (UTC) of every
step in the session log at the bottom.

Shorthands, on Yesmine's PC in `sentinel-observability`:

```bash
DEMO_DIR=../opentelemetry-demo
APP="docker compose -f docker-compose.app.yml run --rm --no-deps -v $DEMO_DIR/src/flagd:/flagd detector"
```

## 0. Preconditions (both, 15 minutes before)

- [ ] Both PCs on `v0.9-rc2`: `git fetch --tags && git checkout v0.9-rc2`; app images rebuilt
      on Yesmine's PC: `docker compose -f docker-compose.app.yml up -d --build`.
- [ ] Both PCs on mains power; `tailscale status` shows the other PC `active; direct`.
- [ ] Data node healthy: `./scripts/check-data-node.sh` (Nour), `./scripts/check-from-app-node.sh`
      (Yesmine, all ports `open`).
- [ ] Demo in minimal mode (`make start-minimal` in the demo: `compose.yaml` +
      observability + extras; the extras carry the `kafka/sentinel` exporter), **restarted
      the same morning**: after 13 h of running it overloaded the app node (load 27–39,
      swapping) and raised latency incidents that were not faults.
- [ ] App node load average below 8 (`uptime`) and swap stable (`free -h`).
- [ ] Every flag off: `$APP python -m experiments.scenarios restore`.
- [ ] Fresh Groq quota: the session starts on a day with no analysis before it (free plan:
      200,000 tokens/day, 60–80 reports).
- [ ] No incident backlog: dashboard → *Incidents* → **Resolve all…** (operator).
- [ ] `AUTO_ROLLBACK` off: `grep AUTO_ROLLBACK .env` shows `false` or nothing.
- [ ] Commit hash written in the log: `git rev-parse --short HEAD`.

## 1. Warm-up (10 min)

Leave the detector running 10 minutes on the restarted demo before anything is injected.

## 2. No-fault baseline

```bash
$APP python -m experiments.scenarios run baseline
```

Every incident in this window is a false positive. The scenario spec runs it for 60 min;
the session plan says 30 min: agree on one before starting (`docs/experiments.md` is the
reference).

## 3. Fault suite, automatic rollback off (about 2.2 h)

```bash
$APP python -m experiments.scenarios suite
$APP python -m experiments.scenarios suite --from <scenario>   # resume after an interruption
```

Yesmine watches the dashboard (*Overview*, *Incidents*, Live on) and approves nothing: the
evaluation measures detection, report and proposal, and each scenario restores its flag.

## 4. Automatic rollback (2 scenarios)

The rollback runs without an operator only with trust ≥ 75, detection confidence high and
≥ 10 calls behind the anomaly (chapter 03). Scenarios: **cart-failure** (error rate, cart
≈ 43 calls per window in the no-fault run of 2026-12-04) and **product-catalog-lock** (p95,
product-catalog ≈ 150 calls). Checkout and payment average 1.2 calls per window, so
payment-failure and payment-unreachable can never be automatic: that is the gate working.

```bash
AUTO_ROLLBACK=true docker compose -f docker-compose.app.yml up -d analyzer
$APP python -m experiments.scenarios run <scenario>
# check: the incident's disable_feature_flags action is automatic and done, flag back to off
docker compose -f docker-compose.app.yml up -d analyzer          # AUTO_ROLLBACK back to false
```

## 5. Recovery tests (LLM in fallback)

```bash
docker compose -f docker-compose.app.yml -f docker-compose.fallback.yml up -d analyzer
```

Nour runs them on the data node with `benchmarks/recovery_test.py` (`consumer-restart`,
`kafka-stop` 60 s, `offline` 120 s; the collector retries the Kafka export for 300 s). For each: what the dashboard shows, whether the detector and analyzer
keep running, how long until the pipeline is back.

## 6. E6 pipeline load (LLM still in fallback)

```bash
docker compose -f docker-compose.app.yml --profile bench run --rm k6 run \
  -e DEMO_URL=http://<YESMINE_TS_IP>:8080 --summary-export=/results/e6-demo.json /scripts/e6_pipeline.js
```

10 / 50 / 100 users (`benchmarks/k6/e6_pipeline.js`, Nour). Then the analyzer back to the
LLM: `docker compose -f docker-compose.app.yml up -d analyzer`.

## 7. Evaluation

```bash
# data node (or from the app node with `detector` instead of `metrics-consumer`)
docker compose -f docker-compose.data.yml run --rm --no-deps -v "$PWD:/app" \
  --entrypoint python metrics-consumer -m experiments.evaluation \
  --since <start of step 2> --until <end of step 3> --out benchmarks/results
# app node
python -m reporting.evaluation_report benchmarks/results/detection-<stamp>.json \
  --commit <hash> --incidents-from-db
```

The window covers the baseline and the suite only: steps 4–6 change the system on purpose
and are reported separately.

## 8. After

- [ ] `$APP python -m experiments.scenarios restore`; `$APP python -m experiments.scenarios close`
      lists no open record.
- [ ] Analyzer back to normal (`docker compose -f docker-compose.app.yml up -d analyzer`).
- [ ] Results committed (`benchmarks/results/`, `docs/evaluation.md`, `docs/evaluation/`).

## Session log

| Step | Start (UTC) | End (UTC) | Notes |
|---|---|---|---|
| Commit | | | |
| Warm-up | | | |
| Baseline | | | |
| Suite | | | |
| Auto rollback | | | |
| Recovery tests | | | |
| E6 | | | |
| Evaluation | | | |
