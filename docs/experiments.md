# Fault injection and detection quality (D5, D6, D11)

## Scenarios

`experiments/scenarios.py` switches the OpenTelemetry Demo's feature flags (flagd) by
editing `src/flagd/demo.flagd.json` in place; flagd reloads the file within seconds. Each
run is stored in MongoDB `experiments` with its target service and time window: the ground
truth for the evaluation.

| Scenario | Flag = variant | Target | Expected KPI | Also affected |
|---|---|---|---|---|
| baseline | – (10 min, no fault) | – | – | – |
| payment-failure | paymentFailure = 50% | payment | error_rate | checkout, frontend |
| payment-unreachable | paymentUnreachable = on | checkout | error_rate | frontend |
| cart-failure | cartFailure = 50% | cart | error_rate | frontend, checkout |
| ad-failure | adFailure = on | ad | error_rate | frontend |
| ad-high-cpu | adHighCpu = on | ad | p95_ms | frontend |
| product-catalog-lock | productCatalogLockContention = on | product-catalog | p95_ms | frontend, recommendation, checkout |
| recommendation-cache | recommendationCacheFailure = on | recommendation | p95_ms | frontend |
| shipping-slowdown | intlShippingSlowdown = 5sec | shipping | p95_ms | checkout, frontend |
| kafka-queue | kafkaQueueProblems = on | accounting | p95_ms | fraud-detection, checkout |
| homepage-flood | loadGeneratorFloodHomepage = on | frontend | request_rate | frontend-proxy, product-catalog |

Fault runs last 5 minutes by default (`--duration`). The flag names come from the demo's
`demo.flagd.json`; `list` shows the table above.

## Running (on Yesmine's PC, where the demo and its flag file are)

```bash
DEMO_DIR=~/opentelemetry-demo     # the demo checkout
APP="docker compose -f docker-compose.app.yml run --rm --no-deps -v $DEMO_DIR/src/flagd:/flagd detector"
$APP python -m experiments.scenarios list
$APP python -m experiments.scenarios run payment-failure          # one scenario
$APP python -m experiments.scenarios run baseline                 # false-positive reference
$APP python -m experiments.scenarios suite --gap 600              # all faults, 10 min apart (~2.5 h)
$APP python -m experiments.scenarios restore                      # every flag back to off
```

Ctrl-C or `docker stop` restores the flag before exiting. If the container cannot write
the flag file, add `--user "$(id -u):$(id -g)"` after `run`.

Rules for clean measurements: the detector needs a 10-minute warm-up after a restart, so
start the detector at least 10 minutes before the first scenario; keep the 10-minute gap
so each scenario starts from a normal baseline; run `baseline` once per session.

## Evaluation

```bash
docker compose -f docker-compose.data.yml run --rm --no-deps -v "$PWD:/app" \
  --entrypoint python metrics-consumer -m experiments.evaluation --hours 4 --out benchmarks/results
```

(or from the app node with `detector` instead of `metrics-consumer`.)

- A fault is **detected** if an incident is raised on its target or an "also affected"
  service between its start and 2 minutes after its end (`--grace`).
- **Recall** = detected faults / faults. **Precision** = incidents explained by a fault /
  (explained + false positives); a false positive is an incident outside every fault window.
- **Time to detect** = first matching incident − fault start (the floor is about 50 s: the
  window must close, plus 20 s grace, plus the 15 s detector poll).
- **Root cause named**: an LLM report of a matching incident (not the offline fallback)
  names the target service in its root-cause section. **Remediation proposed**: a matching
  incident proposes `disable_feature_flags` for the injected flag. Both are given as a rate
  over the detected faults.
- The table also shows whether the first incident was on the target itself and whether the
  expected KPI fired; both are inputs for the root-cause discussion
  (`python -m analysis.graph_tools root-causes` ranks the failing services by graph position).

Outputs: `benchmarks/results/detection-<time>.md|csv|json`.
