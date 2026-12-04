# Action engine and human in the loop

## Proposals

After the report, the analyzer proposes actions from fixed rules (the LLM report is
attached, not parsed, so a hallucination cannot trigger an action):

| Action | Mode | When |
|---|---|---|
| `notify` | automatic | every incident |
| `annotate` | automatic | every incident (report attached) |
| `disable_feature_flags` | operator (automatic only with `AUTO_ROLLBACK=true`, see below) | a demo fault flag related to the service is on (`analysis/flags.py` maps services to flags) |
| `check_recent_changes` | operator | error-rate anomaly with no related flag on |
| `restart_service` | operator | error-rate anomaly |
| `scale_out`, `check_downstream` | operator | latency anomaly |
| `check_upstream_traffic` | operator | request-rate anomaly |

Only `notify`, `annotate` and `disable_feature_flags` have a real effect; the others are
guidance and end as `manual`. Restarting or scaling containers would need access to the
Docker daemon, which the app services deliberately do not have.

## Life cycle and atomicity

Each action has an `id` and a `status`:

```
proposed ──(operator)──▶ approved ──(analyzer)──▶ executing ──▶ done | manual | failed
    └─────(operator)──▶ rejected
```

Automatic actions run when they are proposed. Every other step is one atomic MongoDB
update of that action only (`decide_action`, `claim_approved_action`, `finish_action`,
written by Nour in `storage/mongodb.py`), conditioned on the current status. Consequences,
all covered by unit tests:

- two operators clicking Approve and Reject at the same time: exactly one decision wins;
- two analyzers running at the same time: each approved action is executed exactly once;
- the analyzer never rewrites the other actions of the incident.

Every step is written to the `audit` collection with its actor (`operator:<name>`,
`analyzer`), the old and the new status.

## The one real remediation

`disable_feature_flags` switches the demo's fault flags back to `off` by editing the flagd
file in place; flagd reloads it within a second. It is proposed only when a related flag is
actually on, and runs only after approval. Live test (3 December 2026): `paymentFailure` on
→ `checkout` incident raised 2 min 38 s later with `disable_feature_flags`
(`paymentFailure`) proposed → approved on the dashboard → flag off **2 s** later, result
"switched off: paymentFailure (was 100%)".

## Confidence-based automation (off by default)

With `AUTO_ROLLBACK=true`, the flag rollback runs without an operator only when the
observability trust score is high (≥ 75), the detection confidence is high (z-score ≥ 6, or
the low-volume error rule with ≥ 80 % of calls failing) **and** at least 10 calls are behind
the anomaly (the window's calls, or the sum over the windows a low-volume rule confirmed
on). The last condition came from Nour's review: `payment` runs at 1–2 calls per window in
the demo, where z = 6.7 was a handful of failed calls and the trust score, which only loses
observation points, stayed high. `AUTO_ROLLBACK` is passed to the containers explicitly
(`docker-compose.app.yml`), from `.env` or the shell. Its reason then says it was
automatic, and the incident update is audited as usual. Every other action keeps its mode;
restarts and scaling are never automatic. The default is off, so the demo and the evaluation
keep a human approval for every rollback.

## Human in the loop

The dashboard is read-only for everyone (viewer). Only a signed-in operator (name + shared
`OPERATOR_PASSWORD`) sees Approve, Reject and Mark resolved; five wrong passwords lock the
login for 30 s. No action other than `notify` and `annotate` runs without an operator.

## Limits

- One shared operator password; no per-user accounts or two-person approval.
- `disable_feature_flags` is specific to the demo; in production the equivalent would be a
  rollback or a feature-flag service API.
- An action left in `executing` by a crash of the analyzer is not retried automatically.
- The confidence-based rule is off by default and was not used in the evaluation; its
  thresholds (trust ≥ 75, z ≥ 6 or ≥ 80 % errors, ≥ 10 calls) are design choices, not tuned
  on data.
