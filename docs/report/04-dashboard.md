# Dashboard

A Streamlit app (`dashboard/app.py`, port 8501, published only on the app node's
Tailscale IP). It reads through the same storage helpers as the other services, with the
least-privilege `sentinel_app` accounts, and caches reads for 10 s (60 s for the graph).

## Pages

| Page | Shows | Source |
|---|---|---|
| Overview | one-line pipeline status, consumer heartbeats (up / stale / down), active incidents, actions waiting for an operator, latest notifications, latest 30 s window of every service | Redis heartbeats and notifications, MongoDB `service_kpis` and `incidents` |
| Services | request rate, error rate and p50/p95/p99 over the last 2 h for one service, with its incidents drawn as red dashed lines; callers, callees and dependencies | Redis KPI series, MongoDB `incidents`, Neo4j |
| Dependency graph | the service call graph active in the last N minutes (edges in red when they have errors), databases and brokers | Neo4j |
| Incidents | every incident, unresolved first: value, baseline, detection rule and window; the observability trust score with its four components, notes and the detection confidence; the AI report; the actions with their status, result and who decided them; the audit trail on demand | MongoDB `incidents`, `audit` |

**Live mode.** A sidebar switch re-reads the databases every 10 s (a Streamlit fragment, so
only the page body reruns and an open incident stays open); off by default.

## Roles

Read-only for everyone by default. Operators sign in from the sidebar (name + shared
`OPERATOR_PASSWORD`); only then do Approve, Reject, Mark resolved and Resolve all appear (Resolve all closes
every open or action-proposed incident, one audited update each, and skips incidents the
analyzer is working on). Decisions go
through the atomic `decide_action` helper with actor `operator:<name>`, so the audit trail
records who decided what; if someone else decided first, the operator is told instead of
overwriting. Live check: with no password configured, the Incidents page shows no decision
button on any of 43 incidents.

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
