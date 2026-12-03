# Slide outline (about 15 minutes + demo)

Owner per slide in brackets. Numbers marked *pending* come from the evaluation.

1. **Title**: Sentinel, a NoSQL observability platform. Team, course, date. [both]
2. **Problem**: microservices fail in ways a single metric does not explain; the signals
   (metrics, traces, logs, topology) live in different shapes. [Yesmine]
3. **Architecture**: two PCs over Tailscale; demo → collector → Kafka → consumers → four
   databases → detector, analyzer, dashboard (diagram from `docs/architecture.md`). [Nour]
4. **Why four databases**: one per access pattern (Redis current state, MongoDB history and
   documents, Neo4j graph, Elasticsearch logs). [Nour]
5. **Comparative study**: E1–E6 results, one chart per question. [Nour]
6. **Detection**: z-score with warm-up and noise floors; low-volume error and latency rules;
   baseline exclusions; dedup. One chart: a KPI series with the incident marked. [Yesmine]
7. **AI analysis**: evidence package from the four databases → bounded prompt → report;
   offline fallback. Show one real report. [Yesmine]
8. **Action engine and human in the loop**: life cycle diagram, atomic transitions, audit,
   read-only viewers. [Yesmine]
9. **Security**: least-privilege accounts, permission tests, Tailscale ACLs, limits (Neo4j
   Community). [Nour]
10. **Live demo** (5 minutes, `docs/demo-script.md`). [Yesmine presents, Nour watches the
    data node]
11. **Evaluation**: recall, precision, time to detect, root cause, remediation (*pending*);
    per-scenario chart. [Yesmine]
12. **Limits and future work**: detection delay floor, fixed thresholds, no seasonality,
    shared operator password, demo-specific remediation; trust score, incident memory,
    natural-language queries. [both]
13. **Conclusion**: what works end to end, what we measured, what we would do next. [both]

Backup slides: data model, telemetry formats, recovery tests, full scenario table.
