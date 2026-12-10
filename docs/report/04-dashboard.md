# Dashboard

A Streamlit app (`dashboard/app.py`, port 8501, published only on the app node's
Tailscale IP). It reads through the same storage helpers as the other services, with the
least-privilege `sentinel_app` accounts, and caches reads for 10 s (60 s for the graph).

## Pages

Built so that someone new to the project understands it from the dashboard alone: plain
words instead of field names, a unit on every number, a help tooltip on every technical
term (z-score, p95, trust score, blast radius; all listed in the sidebar under *What do
these words mean?*), and one colour per meaning, always with a word next to it (green OK /
healthy, orange late / degraded, red down).

| Page | Shows | Source |
|---|---|---|
| Overview: *How Sentinel works, live* | one sentence on what Sentinel does; the pipeline strip Demo → Collector → Kafka → Consumers → MongoDB / Redis / Neo4j / Elasticsearch → Detector → Analyzer → Actions, each stage with its state, one number and its last sign of life; services healthy / degraded / down, active incidents (unresolved, last 15 min), last detection; one plain sentence per active incident with a link to its story | `storage.status.pipeline_status()` when available, otherwise read by the dashboard: Redis heartbeats and keys, newest MongoDB span and KPI, Neo4j nodes and newest edge, Elasticsearch log count and newest log |
| Incident story | a plain summary (what broke, which service, since when, status); a timeline with the time between steps: fault injected (from `experiments`), anomaly detected (value against the normal level, z-score), evidence gathered, AI report, fix proposed, approved or rejected and by whom, fix applied, service recovered (first window back near its baseline); *Why we think so*: each piece of evidence with a badge naming the database it came from; the AI report split into facts, hypotheses and recommendations, with the trust score in one sentence; Approve / Reject for operators only | MongoDB `incidents`, `audit`, `experiments`, `service_kpis`, `spans`; Redis; Neo4j; Elasticsearch (evidence rebuilt read-only by `evidence_builder`) |
| Services | one card per service with its state right now; traffic, errors and latency (median, p95, p99) over the last 2 h with incident periods shaded (anomalous window to the moment the fix was applied); services silent for over an hour are listed but not drawn | Redis latest KPI and KPI series, MongoDB `incidents` |
| Dependency graph | the call graph coloured by health, databases as cylinders; *What if this service fails?* shows the blast radius (services affected with their distance, the entry point users would notice it on), with the service of the active incident preselected | Neo4j, `analysis.graph_tools.what_if` |

**Live and demo modes.** *Live* re-reads the databases every 10 s (a Streamlit fragment, so
only the page body reruns). *Demo mode* turns live on, enlarges the text and hides the
detail tables, for presenting. Views can be bookmarked:
`?page=Incident+story&incident=<id>&demo=1`, `?page=Services&service=payment`,
`?page=Dependency+graph&focus=payment`.

Screenshots of a full `paymentFailure` run (4 December 2026, fault injected 16:54:40 UTC,
detected after 86 s, rollback applied 19 s after approval, service back 57 s later) are in
`docs/report/screenshots/`.

## Roles

Read-only for everyone by default. Operators sign in from the sidebar (name + shared
`OPERATOR_PASSWORD`); only then do Approve, Reject, Mark resolved and Resolve all appear (Resolve all closes
every open or action-proposed incident, one audited update each, and skips incidents the
analyzer is working on). Decisions go
through the atomic `decide_action` helper with actor `operator:<name>`, so the audit trail
records who decided what; if someone else decided first, the operator is told instead of
overwriting. Live check: with no password configured, the incident page (before the
redesign) showed no decision button on any of 43 incidents. Messages shown on screen never contain addresses or
passwords (redacted).

## Failure behaviour

- A database that cannot be used (wrong credentials, missing permission, unreachable) is
  shown as a red banner naming the database, the user and the `.env` variable to check; the
  other pages keep working.
- Every read goes through a wrapper that shows a warning instead of crashing the page.

## Limits

- Polling, not push: the page refreshes every 10 s in live mode, otherwise on interaction or
  with the Refresh button (Redis pub/sub is available but not used by Streamlit here).
- One shared operator password; sessions end when the tab is closed or the dashboard
  restarts.
- Not built for many concurrent users (one Streamlit process).
