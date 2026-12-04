# Dashboard screenshots (4 December 2026, demo mode, 1440 px wide)

One `paymentFailure` run on the dashboard of `feat/dashboard-demo`: flag set to 100 % at
16:54:40 UTC, `payment` detected at 16:56:07 (low-volume error rule), rollback approved at
16:58:13 by `operator:yesmine-rehearsal` and applied at 16:58:32, error rate back to normal
in the window ending 16:59:30. The AI reports are offline fallbacks: Groq's daily quota was
used up (HTTP 429). The run is recorded in `experiments` as `invalid` (not scored).

| File | Page |
|---|---|
| `01-overview-fault.png` | Overview during the fault |
| `02-incident-waiting-for-operator.png` | Incident story before the decision |
| `03-incident-recovered.png` | Incident story after approval and recovery |
| `04-services-payment.png` | Services, payment selected |
| `05-dependency-graph-what-if-payment.png` | Dependency graph, blast radius of payment |
| `06-overview-after.png` | Overview after the rollback |
