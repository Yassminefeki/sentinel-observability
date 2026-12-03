# AI analysis: evidence package, prompt, fallback

## Flow

The analyzer polls MongoDB every 20 s and claims the oldest `open` incident atomically
(`claim_open_incident`: `open` → `analyzing`, so two analyzers never take the same one).
For each incident it builds an evidence package from the four databases, turns it into a
prompt, asks the LLM for a report, proposes actions (next chapter) and stores everything
on the incident (`report`, `actions`, `llm_model`, `offline_report`). Measured on live data:
evidence in 2.0 s, report in 3.3 s; incidents are analyzed 10–20 s after they are raised.

## Evidence package

All evidence covers the 15 minutes before the end of the anomalous window.

| Section | Source | Content (bounded) |
|---|---|---|
| KPI history | MongoDB `service_kpis` | last 30 minutes of 30 s windows: calls, error rate, p95 |
| Error spans | MongoDB `spans` | 10 most recent error spans: name, duration, status message, peer, trace id |
| Slowest spans | MongoDB `spans` | 5 slowest spans |
| Top error logs | Elasticsearch | 5 most frequent ERROR/FATAL messages of the service |
| Recent logs | Elasticsearch | 15 most recent WARN/ERROR/FATAL lines |
| Neighbours | Neo4j | direct callers and callees with call and error counts |
| Upstream impact | Neo4j | services that call it within 3 hops (who is affected) |
| Dependencies | Neo4j | databases and brokers it uses |

Each source is fetched independently: if one database is down or refuses access, its
section contains the error and the analysis continues with the others (tested with Neo4j
down, and live when Elasticsearch security was switched on before the app had its
credentials).

## Observability trust score

Before the prompt is built, `analysis/trust.py` scores the evidence itself, 0–100, four
components of 25 points:

| Component | Full score when | Lower when |
|---|---|---|
| Freshness | the incident was raised within 60 s of the end of its window | detection lagged (0 from 10 minutes): stalled pipeline, stale data |
| Observations | 30 KPI windows in the last 15 minutes and ≥ 30 calls in the anomalous window | few windows (gaps, new service) or few calls (a z-score over 3 calls is weak) |
| Signals | metrics, traces and logs each returned data | a source answered with nothing (half) or failed (zero) |
| Graph | the service has neighbours in Neo4j (0.7) and dependencies or upstream callers (0.3) | the service is unknown to the graph or Neo4j is down |

High ≥ 75, medium ≥ 50, low below. The score and its notes ("3 calls in the anomalous
window", "no logs in the window", ...) are stored on the incident (`trust`), shown on the
dashboard and written into the prompt, which asks the model to lower its confidence when
the score is not high. A separate **detection confidence** grades the detection itself:
z-score ≥ 6 high, ≥ 4 medium; the low-volume error rule high at ≥ 80 % errors, medium
otherwise; the low-volume latency rule medium.

## Prompt

The prompt states the anomaly (service, metric, value, baseline mean, z-score, window), the
trust score, and
asks for a short Markdown report with fixed sections: **Summary**, **Probable root cause**
(with a confidence level), **Impact** (upstream services) and **Recommended actions**, using
only the evidence and saying when evidence is missing. Each evidence section is serialized
as compact JSON and cut at 2,500 characters; the whole prompt at 14,000 characters
(about 3,500 tokens). The limit keeps one analysis well inside the free Groq plan
(8,000 tokens per minute for `openai/gpt-oss-120b`).

## Model and provider abstraction

`analysis/llm_client.py` exposes `generate(prompt) -> str` behind a provider interface:

- `OpenAICompatibleProvider`: any OpenAI-compatible chat API, standard library only (no
  SDK), configured by `LLM_API_KEY`, `LLM_MODEL` and optionally `LLM_BASE_URL`. Default:
  Groq, model `openai/gpt-oss-120b`, temperature 0.2, at most 1,024 output tokens, 30 s
  timeout.
- `FallbackProvider`: offline, no network; returns a templated report built from the first
  lines of the prompt.

The fallback is used when no key is set, and automatically when the remote call fails
(HTTP error, rate limit, timeout, empty or malformed answer). The incident records
`offline_report: true` so the dashboard and the evaluation can tell the two apart.

## What the reports got right (live, 3 December 2026)

- `paymentFailure`: both the `payment` and `checkout` reports named the real cause, the
  payment service rejecting charges with "Invalid token", and the checkout report traced
  its own failures down to payment.
- A dry run on a `checkout` latency anomaly pointed at slow `product-catalog` spans found
  in the evidence.
- A `load-generator` error-rate incident was explained as failed calls to the agent
  service, which minimal mode does not start; this is why `load-generator` is no longer
  scored.

The share of correct root causes over the full scenario suite is measured in the
[evaluation](05-evaluation.md) (`root_cause_named`).

## Limits

- The LLM sees only what the evidence contains; a cause outside the 15-minute window or the
  four databases cannot be found.
- Reports are not deterministic (temperature 0.2) and can sound confident when evidence is
  thin; the prompt asks for a confidence level and for missing evidence to be stated.
- Evidence goes to an external API (Groq). It contains service names, span names and log
  lines from the demo, no user data; a real deployment would need a self-hosted model or a
  data-processing agreement.
- The free plan's rate limit allows a few analyses per minute; a burst of incidents falls
  back to offline reports.
