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

Per-scenario table and charts: `docs/evaluation.md` (*pending*).

## Results already measured (live tests, 3 December 2026)

These were single runs during development, not the evaluation itself:

| Test | Result |
|---|---|
| `paymentFailure` 100 %, z-score only | not detected (1–4 calls per window) |
| `paymentFailure` 100 %, low-volume error rule | `checkout` 1 min 56 s, `payment` 2 min 27 s; both reports named the payment service ("Invalid token"); no false alarm during the test |
| Approved `disable_feature_flags` | flag off 2 s after approval |
| Least-privilege accounts (gate G1) | 17/17 permission checks as expected |

## Threats to validity

- Scenarios run on the demo's synthetic traffic, which is flat and low; real traffic has
  seasonality and higher volumes.
- One run per scenario: no confidence intervals unless the suite is repeated.
- The root-cause criterion is a text match on the target service name: a report can name
  the service for the wrong reason, or describe the right cause in other words.
- The LLM is non-deterministic and rate-limited; offline reports are counted separately.
