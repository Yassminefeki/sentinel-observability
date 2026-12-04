# Detection method and its limits

## Input

The metrics consumer turns the span-metrics connector's RED metrics into one KPI window per
service every 30 s (`service_kpis`): calls, errors, request rate, error rate and
p50/p95/p99 latency. The detector reads the last 2 hours of windows per service from Redis
(`sentinel:kpi:series:<service>`), every 15 s, and scores each new window exactly once.
A window with no document means no traffic (data contract), so gaps are filled with zero
calls before scoring. A gap of more than 15 minutes is treated as an outage instead (PCs
off, consumers down): the windows before it are dropped and the service warms up again
(10 minutes) before it is scored. Without this, Redis still holding the previous evening's
windows turned the night into a zero-traffic baseline, and the normal morning request rate
of every service was flagged (16 false alarms in the first no-fault run, 2026-12-04).

## Rules

| Rule | Applies when | Fires when | Method tag |
|---|---|---|---|
| z-score, error rate | window has ≥ 5 calls | z ≥ 3 against the previous hour **and** error rate ≥ 5 % | `zscore` |
| z-score, p95 latency | window has ≥ 5 calls | z ≥ 3 (increase only) | `zscore` |
| z-score, request rate | always | \|z\| ≥ 3 (increase or drop) | `zscore` |
| Low-volume errors | window has < 5 calls | over the last 5 windows: ≥ 3 errors, ≥ 50 % failed, ≥ 30 points above the service's historical error ratio, and an error in the newest window | `low_volume` |
| Low-volume latency | window has 1–4 calls | in ≥ 2 of the last 4 windows with traffic (newest included): p95 ≥ 3 × the baseline median **and** ≥ 200 ms above it | `low_volume_latency` |

The z-score uses the sample mean and standard deviation of the previous 120 windows (1 h),
with a warm-up of 20 windows (10 minutes) and a noise floor per metric (0.02 for the error
rate, 5 ms for p95, 0.2 req/s for the request rate), so a perfectly flat baseline does not
turn a tiny change into a huge score. The low-volume rules exist because most demo
services receive only a few calls per window: on 3 December, 94 % of `checkout`'s windows
and 68 % of `shipping`'s had fewer than 5 calls. The latency thresholds can be changed in
`.env` (`DETECTOR_LATENCY_FACTOR`, `_MIN_DELTA_MS`, `_CONFIRM`, `_LOOKBACK`).

## Keeping the baseline clean

Windows that overlap an injected fault (MongoDB `experiments`, plus 2 minutes after its
end, for every service) or a recent incident of the same service (2 minutes before to
15 minutes after) are removed from the baseline. Only baseline windows are removed: the
windows being scored are never excluded, otherwise an ongoing fault would hide itself.
Without this, a fault that was injected less than an hour ago inflates the mean and
deviation and can hide the next one (unit test
`test_previous_fault_hides_a_new_one_until_it_is_excluded`).

## Turning an anomaly into one incident

Each anomaly takes a Redis lock `incident:dedup:<service>:<metric>` with `SET NX EX 300`:
only the first detection in 5 minutes becomes an incident in MongoDB. The traffic
generator (`load-generator`) and the browser spans (`frontend-web`) are not scored: the
first has a constant background error rate from calls to a service that minimal mode does
not start, and the second arrives in bursts when browsers flush their spans.

## Measured behaviour (live tests, 3 December 2026)

| Test | Result |
|---|---|
| `paymentFailure` = 100 %, before the low-volume rule | `payment` and `checkout` at 100 % errors with 1–4 calls per window: **not detected** |
| Same, with the low-volume error rule | `checkout` detected after **1 min 56 s**, `payment` after **2 min 27 s**, no false alarm during the test |
| `intlShippingSlowdown` = 5 s, low-volume latency rule | see `docs/evaluation.md` (measured during the scenario suite) |

Recall, precision and time to detect over the full scenario suite are in
[evaluation](05-evaluation.md).

## Limits

- **Detection delay is bounded below** by the window length: a window closes 30 s after
  it starts, is written about 20 s later, and the detector polls every 15 s, so even an
  obvious fault takes about 50 s; the low-volume rules add one or two more windows.
- **Thresholds are fixed by hand**, not learned; they were chosen before the evaluation and
  must not be tuned on the evaluation scenarios themselves.
- **One baseline per service**: no daily or weekly seasonality (the demo traffic is flat,
  a real shop is not).
- **Fault propagation**: a fault in `payment` also raises incidents on `checkout`; the
  detector does not group them. The analyzer's graph evidence and the root-cause ranking in
  `analysis/graph_tools.py` are what relate them.
- **Excluded services are blind spots**: a real problem in `load-generator` or in the browser
  would not be reported.
- **Request-rate drops to zero are not scored**: a service that stops completely has no new
  window to score (Nour's `graph_tools` "silent service" check covers this case).
