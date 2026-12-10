# Demo script (5 minutes)

Story: a healthy shop → a payment fault is injected → Sentinel sees it in the telemetry →
opens an incident → the AI report explains it → an operator approves the rollback → the
shop recovers. Every step is shown live; the timings below were measured on the real
system, so the waits are predictable.

| Step | 3 Dec 2026 | 4 Dec 2026 (rehearsal) |
|---|---|---|
| Fault on → incident raised (low-volume error rule) | 1 min 56 s (`checkout`) | 86 s (`payment`) |
| Incident → AI report and proposed actions | 10–20 s | 21 s |
| Approve → flag switched off and the fix applied | 2 s | 19 s |
| Fix → error rate back to normal | – | 57 s |

The incident lands on `payment` or `checkout`, whichever service the low-volume rule
confirms first; the story is the same.

## Before the audience arrives (15 minutes before)

- [ ] Both PCs on mains power, Tailscale up (`tailscale status`: `nour-pc` active).
- [ ] Data node healthy: `./scripts/check-data-node.sh` on Nour's PC; from Yesmine's PC
      `./scripts/check-from-app-node.sh` (all ports `open`).
- [ ] Demo running in minimal mode for at least **10 minutes** (detector warm-up), every
      fault flag `off` (`http://localhost:8080/feature/`).
- [ ] App stack up: `docker compose -f docker-compose.app.yml ps` (detector, analyzer,
      dashboard `Up`), no `ERROR` in `docker compose -f docker-compose.app.yml logs --since 5m`.
- [ ] `OPERATOR_PASSWORD` set in `.env`; the presenter knows it (do not show `.env`).
- [ ] Browser tabs, in this order: dashboard `http://<YESMINE_TS_IP>:8501` (Overview),
      demo shop `http://localhost:8080`, flags `http://localhost:8080/feature/`,
      Jaeger `http://localhost:8080/jaeger/ui`.
- [ ] Dashboard: sign in as operator in the sidebar, then *Incident story* → **Resolve all…**
      so the page starts clean (each closure is audited; incidents being analyzed are left).
- [ ] Check the AI: if the newest report starts with "[offline fallback report", Groq is
      rate-limited; plan to say so (see "If something goes wrong").
- [ ] Do not build images or run heavy jobs on Yesmine's PC during the demo: CPU contention
      there raises real latency incidents (seen on 3 Dec: 11 p95 incidents while test
      containers were building).
- [ ] Dashboard: switch on **Demo mode** in the sidebar (or open it with `?demo=1`): live
      refresh every 10 s, larger text, detail tables hidden.
- [ ] Backup video open in another window (see "If something goes wrong").

## Script

**0:00 – Healthy state (45 s).** Dashboard → *Overview*: read the one-sentence summary,
then walk the pipeline strip left to right (demo → collector → Kafka → consumers →
MongoDB, Redis, Neo4j, Elasticsearch → detector → analyzer → actions), each stage green
with its last sign of life. Below it: every service healthy, 0 active incidents.
*Dependency graph*: the call graph rebuilt from traces in Neo4j.

**0:45 – Inject the fault (15 s).** Flags tab → `paymentFailure` → `100%`. "Every card
payment now fails, the way a bad deploy or an expired token would."

**1:00 – The telemetry shows it (75 s, while the detector confirms).**
- Shop tab: place an order → checkout fails.
- Jaeger: the failed `PlaceOrder` trace, red `Charge` span with *Invalid token*.
- Dashboard → *Services* → `payment`: error rate rising.
- Explain why it takes 1.5–2 minutes: payment and checkout have only 1–4 calls per 30 s
  window, too few for a z-score, so the low-volume rule waits for at least 3 errors and
  50 % failures over the last 5 windows. A busier service is caught in one window.

**2:15 – Incident (30 s).** *Overview*: the service turns orange (degraded) and *What is
wrong right now* shows one plain sentence. Click **Open story**: the *Incident story*
page opens on it, with its summary and the timeline (fault injected → anomaly detected,
with the time between them).

**2:45 – Evidence and AI report (60 s).** *Why we think so*: each piece of evidence with
a badge naming its database: KPI history (MongoDB, Redis), error spans (MongoDB), error
logs (Elasticsearch), callers and dependencies (Neo4j). Then the report (Groq,
`openai/gpt-oss-120b`), split into facts, hypotheses and recommendations, with the trust
score in one sentence. Show the proposed actions: `notify` and `annotate` already done
automatically; `disable_feature_flags` (`paymentFailure`) and `restart_service` waiting
for an operator; the timeline says *Waiting for an operator*.

**3:45 – Human in the loop (30 s).** Sign out → the buttons disappear (viewer is
read-only). Sign back in → **Approve** `disable_feature_flags`. Within about 20 s the
action shows `done`, result "switched off: paymentFailure (was 100%)"; the flags tab shows
`off`. The timeline gains *approved by operator:…* and *fix applied*, each with its delay.
(The audit trail toggle is hidden in demo mode; switch demo mode off to show it.)

**4:15 – Recovery (30 s).** Shop: an order goes through. The timeline ends with *service
recovered* (about a minute after the fix). *Services* → `payment`: error rate back to 0,
the incident period shaded on the chart. *Dependency graph* → *What if this service
fails?* on `payment`: the blast radius, the services that would notice. Leave
`restart_service` unapproved: "not needed, and restarts stay manual by design". Then
**Mark resolved**.

**4:45 – Close (15 s).** "Detected in about two minutes, explained in seconds, fixed with
one click, and every step recorded."

## If something goes wrong

| Problem | What to do |
|---|---|
| No incident after 3 minutes | Keep talking over the telemetry (Jaeger, *Services*); if still nothing at 4:00, switch to the backup video at the incident step |
| Report says "offline fallback" (Groq down or rate-limited) | Say so: the pipeline keeps working without the LLM; show the evidence and the proposed actions, which do not depend on it |
| Approve has no effect after 60 s | Check the analyzer is `Up`; switch the flag off by hand in the flags tab and continue with recovery |
| Data node unreachable | Backup video; do not debug in front of the audience |

## After the demo

Flags tab: every flag `off`. Dashboard: **Resolve all…** for the demo incidents.
Screenshots of every step of a full run: [report/screenshots](report/screenshots/).
