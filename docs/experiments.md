# Fault injection and detection quality (D5, D6, D11)

## Scenarios (frozen specification)

`experiments/scenarios.py` switches the OpenTelemetry Demo's feature flags (flagd) by
editing `src/flagd/demo.flagd.json` in place; flagd reloads the file within seconds. Each
run is stored in MongoDB `experiments` with its target service, time window and the
expectations below: the ground truth for the evaluation.

The table is generated from the code (`python -m experiments.scenarios spec`); a unit test
fails if the two differ, so change the scenario in the code and paste the new output here.

<!-- spec:start -->
| Scenario | Flag = variant | Target | Detected on | Expected KPI | Expected root cause | Expected remediation | Duration | Cooldown | In suite |
|---|---|---|---|---|---|---|---|---|---|
| baseline | - | - | - | - | none (every incident is a false positive) | none | 60 min | - | yes |
| payment-failure | paymentFailure = 50% | payment | payment, checkout, frontend | error_rate | payment rejects charges (paymentFailure) | disable_feature_flags [paymentFailure] | 5 min | 10 min | yes |
| payment-unreachable | paymentUnreachable = on | checkout | checkout, frontend | error_rate | checkout cannot reach payment (paymentUnreachable) | disable_feature_flags [paymentUnreachable] | 5 min | 10 min | yes |
| cart-failure | cartFailure = 50% | cart | cart, frontend, checkout | error_rate | cart operations fail (cartFailure) | disable_feature_flags [cartFailure] | 5 min | 10 min | yes |
| ad-failure | adFailure = on | ad | ad, frontend | error_rate | ad requests fail (adFailure) | disable_feature_flags [adFailure] | 5 min | 10 min | yes |
| ad-high-cpu | adHighCpu = on | ad | ad, frontend | p95_ms | ad is CPU-bound, latency rises (adHighCpu) | disable_feature_flags [adHighCpu] | 5 min | 10 min | yes |
| product-catalog-lock | productCatalogLockContention = on | product-catalog | product-catalog, frontend, recommendation, checkout | p95_ms | product-catalog requests wait on a lock (productCatalogLockContention) | disable_feature_flags [productCatalogLockContention] | 5 min | 10 min | yes |
| recommendation-cache | recommendationCacheFailure = on | recommendation | recommendation, frontend | p95_ms | recommendation cache broken, slower responses (recommendationCacheFailure) | disable_feature_flags [recommendationCacheFailure] | 5 min | 10 min | yes |
| shipping-slowdown | intlShippingSlowdown = 5sec | shipping | shipping, quote, checkout, frontend | p95_ms | shipping quotes for international orders take 5 s (intlShippingSlowdown) | disable_feature_flags [intlShippingSlowdown] | 5 min | 10 min | yes |
| kafka-queue | kafkaQueueProblems = on | accounting | accounting, fraud-detection, checkout | p95_ms | Kafka consumers fall behind (kafkaQueueProblems) | disable_feature_flags [kafkaQueueProblems] | 5 min | 10 min | **no** |
| homepage-flood | loadGeneratorFloodHomepage = on | frontend | frontend, frontend-proxy, product-catalog | request_rate | traffic surge on the home page (loadGeneratorFloodHomepage) | disable_feature_flags [loadGeneratorFloodHomepage] | 5 min | 10 min | yes |

Suite: 9 fault scenarios, about 2.2 h including cooldowns; baseline run separately (60 min).
<!-- spec:end -->

- **Detected on**: an incident on any of these services, between the fault start and 2 min
  after its end, counts as a detection (the target first: `On target` in the evaluation).
- **Expected root cause**: the analysis report counts as correct if its root-cause section
  names the target service (experiments/evaluation.py, `names_service`).
- **Expected remediation**: the action engine proposes `disable_feature_flags` for the
  injected flag (`proposes_flag_rollback`); `analysis/flags.py` lists the flags it may
  propose for each service.
- Variants verified against the demo's `demo.flagd.json` (3 Dec 2026); the runner re-checks
  them against the actual file at start and refuses an unknown flag or variant.

Freeze decisions (to confirm together at the P1 meeting, then merge):

1. **kafka-queue is out of the suite.** Its target `accounting` (and `fraud-detection`) did not
   appear in the live service list on 3 Dec (the demo runs in minimal mode), and
   `analysis/flags.py` has no entry for `accounting`: it could not be detected or remediated,
   which would lower recall for a reason unrelated to the detector. It stays runnable by hand.
2. **Baseline: 60 min**, run once per measurement session after the 10-minute detector
   warm-up; every incident during it is a false positive.
3. **Cooldown: 10 min** after every fault scenario, so each one starts from a normal baseline.
4. Count: 10 fault scenarios are defined (11 entries with the baseline); **9 are in the suite**.

## Running (on Yesmine's PC, where the demo and its flag file are)

```bash
DEMO_DIR=~/opentelemetry-demo     # the demo checkout
APP="docker compose -f docker-compose.app.yml run --rm --no-deps -v $DEMO_DIR/src/flagd:/flagd detector"
$APP python -m experiments.scenarios list
$APP python -m experiments.scenarios run payment-failure          # one scenario
$APP python -m experiments.scenarios run baseline                 # false-positive reference (60 min)
$APP python -m experiments.scenarios suite                        # the 9 suite scenarios (~2.2 h)
$APP python -m experiments.scenarios suite --from cart-failure    # resume after an interruption
$APP python -m experiments.scenarios restore                      # every flag back to off
```

Ctrl-C or `docker stop` restores the flag before exiting. If the data node is unreachable when a run
ends, the flag is still restored and the runner prints the command that closes the record
later. To list and close records left without an `end`:

```bash
$APP python -m experiments.scenarios close                       # list open records
$APP python -m experiments.scenarios close <id> --note "data node offline"   # status invalid
```

An `invalid` run is kept in `experiments` (and still excluded from the detector's baseline)
but not scored by the evaluation. If the container cannot write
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
