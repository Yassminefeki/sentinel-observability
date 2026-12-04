# Evaluation

> **Status: method written, results pending.** The numbers below marked *pending* come
> from the joint measurement session (phase P3 of the completion plan): no-fault
> baseline, full scenario suite, recovery tests. Do not fill them by hand: they are copied
> from `docs/evaluation.md`, which is generated from the evaluation outputs in
> `benchmarks/results/` with the commit hash of the run.

## Questions

1. Does Sentinel notice injected faults, and how fast? (recall, time to detect)
2. How many incidents are false alarms? (precision, false positives during a no-fault run)
3. Does the AI report name the right cause? (root cause named)
4. Does the action engine propose the right fix? (remediation proposed)
5. Does the system recover from component failures? (recovery tests)

## Method

- Faults are injected with the demo's feature flags by `experiments/scenarios.py`
  (Nour); each run is stored in MongoDB `experiments` with its flag, target service,
  services expected to be affected, start and end: the ground truth.
- `experiments/evaluation.py` matches incidents to fault windows (start of the fault to
  2 minutes after its end): a fault is **detected** if an incident is raised on its target
  or an expected-affected service; **time to detect** is the first matching incident minus
  the fault start; a **false positive** is an incident outside every fault window.
- **Root cause named**: a real LLM report (not the offline fallback) of a matching incident
  names the target service in its root-cause section. **Remediation proposed**: a matching
  incident proposes `disable_feature_flags` for the injected flag. Both are rates over the
  detected faults.
- Conditions: detector warmed up for 10 minutes, one scenario at a time, 10 minutes between
  scenarios so each starts from a normal baseline (and the baseline exclusions remove the
  previous fault), both PCs on mains power, commit hash recorded.
- Thresholds were fixed before the evaluation and are not tuned on its scenarios.

## Results

| Metric | Value |
|---|---|
| Faults detected (recall) | *pending* |
| Precision over incidents | *pending* |
| False positives during the no-fault baseline | *pending* |
| Mean time to detect | *pending* |
| Root cause named by the report | *pending* |
| Correct remediation proposed | *pending* |

Per-scenario table and chart: `docs/evaluation.md` (*pending*), generated after the session
from the evaluation output, never written by hand:

```
# data node (docs/experiments.md)
docker compose -f docker-compose.data.yml run --rm --no-deps -v "$PWD:/app" \
  --entrypoint python metrics-consumer -m experiments.evaluation \
  --since <session start> --until <session end> --out benchmarks/results
# any machine with the repository
python -m reporting.evaluation_report benchmarks/results/detection-<stamp>.json \
  --commit <hash> --incidents-from-db
```

`--incidents-from-db` also counts how the run's incidents were analysed: real LLM report,
offline fallback (with its reason, such as the Groq rate limit) or none. *Root cause named*
counts LLM reports only, so this count is reported next to it.

The generator (`reporting/evaluation_report.py`) refuses an output with no experiments or
no commit hash, prints the source file and commit on the page, and draws one chart: time to
detect per scenario, fastest first, with missed faults labelled "not detected".

## Results already measured (live tests, 3 December 2026)

These were single runs during development, not the evaluation itself:

| Test | Result |
|---|---|
| `paymentFailure` 100 %, z-score only | not detected (1–4 calls per window) |
| `paymentFailure` 100 %, low-volume error rule | `checkout` 1 min 56 s, `payment` 2 min 27 s; both reports named the payment service ("Invalid token"); no false alarm during the test |
| Approved `disable_feature_flags` | flag off 2 s after approval |
| Least-privilege accounts (gate G1) | 17/17 permission checks as expected |

## Gate G2 smoke test (`v0.9-rc`, 3 December 2026)

End-to-end check on the release candidate (`09c6130`) before the measurements; not part of
the evaluation.

| Step | Result |
|---|---|
| Demo and app stack restarted | 21:41 UTC; three consumers with heartbeats, data node reachable |
| 10-minute warm-up | 3 latency incidents at 21:47 (`ad`, `cart`, `flagd`): services starting up cold, compared against a baseline from before the restart |
| `paymentFailure` → 100 % | 21:52:59 UTC |
| Detection | `checkout` after **97 s** (low-volume error rule), `payment` after about 3 min |
| Trust score | 90/100 (high), "6 calls in the anomalous window"; detection confidence medium |
| Actions | `notify`, `annotate` automatic; `disable_feature_flags` proposed to the operator |
| AI report | offline fallback: Groq's daily token quota was used up (see below) |
| Approval → rollback | flag off **11 s** after approval, every step in `audit` (proposed → approved → executing → done) |
| Recovery | `checkout` back to 0 errors from the next window |

The approval went through the dashboard's `decide_action` helper with actor
`operator:smoke-test`; the sign-in and buttons were tested separately (#16, #17). The
smoke incidents are tagged `phase: smoke` and resolved; the development incidents before
it are tagged `phase: dev`.

**Conditions the measurement session must meet**, learned from this run:

- **LLM quota.** Groq's free plan allows 200,000 tokens per day; one analysis uses about
  2,000–3,500, so 60–80 reports a day. The session starts on a fresh quota with no
  incident backlog, or root-cause results become offline fallbacks (counted separately).
- **App node load.** With the full demo (observability and extras compose files) the app
  node (8 threads, 15 GB) ran at load average 27–39 and swapped; latency incidents followed
  (frontend p95 7–12 s) and traffic was low (`checkout` 0–2 calls per window). The session
  runs the demo in minimal mode and checks the load average before the no-fault baseline.

## Threats to validity

- Scenarios run on the demo's synthetic traffic, which is flat and low; real traffic has
  seasonality and higher volumes.
- One run per scenario: no confidence intervals unless the suite is repeated.
- The root-cause criterion is a text match on the target service name: a report can name
  the service for the wrong reason, or describe the right cause in other words.
- The LLM is non-deterministic and rate-limited; offline reports are counted separately.
- Machine load on the app node shows up as latency in the telemetry; a baseline taken under
  load would count those incidents as false positives of the detector.
