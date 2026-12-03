"""30-second window aggregation of OTLP metrics (pure logic, no I/O).

Two outputs per closed window:
- metric windows: one document per (service, metric) with count/sum/min/max/avg
  and, for histograms, p50/p95/p99 interpolated from the bucket counts;
- service KPIs: request rate, error rate and latency percentiles per service,
  derived from the span_metrics connector (calls counter + duration histogram).

Cumulative series (the span_metrics default) are turned into deltas against the
previous point of the same series; the first point of a series only sets the baseline.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from ingestion.otlp import attrs_to_dict, nanos, nanos_to_dt, service_name

TEMPORALITY_DELTA = 1
TEMPORALITY_CUMULATIVE = 2

# span_metrics connector names (new and old collector versions)
DEFAULT_CALLS_NAMES = frozenset({"traces.span.metrics.calls", "calls", "calls_total"})
DEFAULT_DURATION_NAMES = frozenset({"traces.span.metrics.duration", "duration", "latency"})
REQUEST_KINDS = frozenset({"SPAN_KIND_SERVER", "SPAN_KIND_CONSUMER"})


def percentile_from_buckets(bounds: list[float], counts: list[float], q: float) -> float | None:
    """Estimate the q-quantile (0..1) of an explicit-bucket histogram by linear interpolation.

    counts has len(bounds) + 1 entries; bucket i covers (bounds[i-1], bounds[i]],
    the last bucket is (bounds[-1], +inf) and is reported as bounds[-1].
    """
    total = sum(counts)
    if total <= 0:
        return None
    rank = q * total
    cumulative = 0.0
    for i, c in enumerate(counts):
        if c <= 0:
            continue
        if cumulative + c >= rank:
            if i >= len(bounds):  # overflow bucket
                return float(bounds[-1]) if bounds else None
            lower = 0.0 if i == 0 else float(bounds[i - 1])
            upper = float(bounds[i])
            if i == 0 and upper < 0:
                lower = upper
            frac = (rank - cumulative) / c
            return lower + (upper - lower) * frac
        cumulative += c
    return float(bounds[-1]) if bounds else None


def _num(dp: dict) -> float | None:
    if "asDouble" in dp:
        return float(dp["asDouble"])
    if "asInt" in dp:
        return float(int(dp["asInt"]))
    return None


def window_start(ts: datetime, window_s: int) -> datetime:
    epoch = int(ts.timestamp())
    return datetime.fromtimestamp(epoch - epoch % window_s, tz=UTC)


@dataclass
class _Acc:
    """Accumulator for one (service, metric) inside one window."""

    kind: str
    unit: str
    count: float = 0.0
    total: float = 0.0
    min: float = math.inf
    max: float = -math.inf
    last: float | None = None
    bounds: list[float] | None = None
    buckets: list[float] | None = None

    def add_value(self, v: float) -> None:
        self.count += 1
        self.total += v
        self.min = min(self.min, v)
        self.max = max(self.max, v)
        self.last = v

    def add_hist(
        self,
        count: float,
        total: float,
        bounds: list[float],
        buckets: list[float],
        vmin: float | None,
        vmax: float | None,
    ) -> None:
        self.count += count
        self.total += total
        if vmin is not None:
            self.min = min(self.min, vmin)
        if vmax is not None:
            self.max = max(self.max, vmax)
        if self.bounds is None:
            self.bounds, self.buckets = list(bounds), list(buckets)
        elif self.bounds == list(bounds) and self.buckets is not None:
            self.buckets = [a + b for a, b in zip(self.buckets, buckets, strict=False)]
        # different bounds for the same metric: keep count/sum, skip buckets


@dataclass
class _KpiAcc:
    calls: float = 0.0
    errors: float = 0.0
    bounds: list[float] | None = None
    buckets: list[float] | None = None
    dur_count: float = 0.0
    dur_sum: float = 0.0

    def add_hist(
        self, bounds: list[float], buckets: list[float], count: float, total: float
    ) -> None:
        self.dur_count += count
        self.dur_sum += total
        if self.bounds is None:
            self.bounds, self.buckets = list(bounds), list(buckets)
        elif self.bounds == list(bounds) and self.buckets is not None:
            self.buckets = [a + b for a, b in zip(self.buckets, buckets, strict=False)]


@dataclass
class _Window:
    start: datetime
    metrics: dict[tuple[str, str], _Acc] = field(default_factory=dict)
    # (service, basis) -> acc ; basis "requests" (server/consumer spans) or "all"
    kpis: dict[tuple[str, str], _KpiAcc] = field(default_factory=dict)


class WindowAggregator:
    def __init__(
        self,
        window_s: int = 30,
        grace_s: int = 20,
        calls_names: frozenset[str] = DEFAULT_CALLS_NAMES,
        duration_names: frozenset[str] = DEFAULT_DURATION_NAMES,
        max_series: int = 200_000,
    ) -> None:
        self.window_s = window_s
        self.grace = timedelta(seconds=grace_s)
        self.calls_names = calls_names
        self.duration_names = duration_names
        self.max_series = max_series
        self.windows: dict[datetime, _Window] = {}
        self.prev: dict[tuple, tuple] = {}  # cumulative state per full series
        self.closed_before: datetime | None = None
        self.stats = {"points": 0, "late_points": 0, "skipped_points": 0, "resets": 0}

    # ------------------------------------------------------------------ input
    def add_request(self, payload: dict) -> None:
        for rm in payload.get("resourceMetrics", []) or []:
            res_attrs = attrs_to_dict((rm.get("resource") or {}).get("attributes"))
            service = service_name(res_attrs)
            for sm in rm.get("scopeMetrics", []) or []:
                for metric in sm.get("metrics", []) or []:
                    self._add_metric(service, metric)

    def _add_metric(self, service: str, metric: dict) -> None:
        name = metric.get("name", "")
        unit = metric.get("unit", "")
        if "gauge" in metric:
            for dp in metric["gauge"].get("dataPoints", []) or []:
                v = _num(dp)
                if v is not None:
                    self._acc(dp, service, name, "gauge", unit, lambda a, v=v: a.add_value(v))
        elif "sum" in metric:
            s = metric["sum"]
            monotonic = bool(s.get("isMonotonic"))
            cumulative = int(s.get("aggregationTemporality", 0)) == TEMPORALITY_CUMULATIVE
            for dp in s.get("dataPoints", []) or []:
                v = _num(dp)
                if v is None:
                    continue
                if monotonic and cumulative:
                    v = self._delta_scalar(service, name, dp, v)
                    if v is None:
                        continue
                kind = "counter" if monotonic else "gauge"
                self._acc(dp, service, name, kind, unit, lambda a, v=v: a.add_value(v))
                if monotonic and name in self.calls_names:
                    self._kpi_calls(service, dp, v)
        elif "histogram" in metric:
            h = metric["histogram"]
            cumulative = int(h.get("aggregationTemporality", 0)) == TEMPORALITY_CUMULATIVE
            for dp in h.get("dataPoints", []) or []:
                bounds = [float(b) for b in dp.get("explicitBounds", []) or []]
                buckets = [float(nanos(c)) for c in dp.get("bucketCounts", []) or []]
                count = float(nanos(dp.get("count")))
                total = float(dp.get("sum", 0.0) or 0.0)
                vmin = float(dp["min"]) if "min" in dp and not cumulative else None
                vmax = float(dp["max"]) if "max" in dp and not cumulative else None
                if cumulative:
                    d = self._delta_hist(service, name, dp, count, total, buckets)
                    if d is None:
                        continue
                    count, total, buckets = d
                if count <= 0:
                    continue
                self._acc(
                    dp,
                    service,
                    name,
                    "histogram",
                    unit,
                    lambda a, c=count, t=total, b=bounds, k=buckets, mn=vmin, mx=vmax: a.add_hist(
                        c, t, b, k, mn, mx
                    ),
                )
                if name in self.duration_names:
                    self._kpi_duration(service, dp, unit, bounds, buckets, count, total)
        else:  # exponentialHistogram / summary are not used by Sentinel
            self.stats["skipped_points"] += 1

    # ---------------------------------------------------------- cumulative
    @staticmethod
    def _series_key(service: str, name: str, dp: dict) -> tuple:
        attrs = attrs_to_dict(dp.get("attributes"))
        return (service, name, tuple(sorted((k, str(v)) for k, v in attrs.items())))

    def _remember(self, key: tuple, value: tuple) -> None:
        if key not in self.prev and len(self.prev) >= self.max_series:
            self.prev.pop(next(iter(self.prev)))  # drop the oldest series
        self.prev[key] = value

    def _delta_scalar(self, service: str, name: str, dp: dict, v: float) -> float | None:
        key = self._series_key(service, name, dp)
        start = nanos(dp.get("startTimeUnixNano"))
        old = self.prev.get(key)
        self._remember(key, (start, v))
        if old is None:
            return None  # baseline
        old_start, old_v = old
        if start != old_start or v < old_v:  # counter reset
            self.stats["resets"] += 1
            return v if start != old_start and start != 0 else None
        return v - old_v

    def _delta_hist(
        self, service: str, name: str, dp: dict, count: float, total: float, buckets: list[float]
    ) -> tuple[float, float, list[float]] | None:
        key = self._series_key(service, name, dp)
        start = nanos(dp.get("startTimeUnixNano"))
        old = self.prev.get(key)
        self._remember(key, (start, count, total, buckets))
        if old is None:
            return None
        old_start, old_count, old_total, old_buckets = old
        if start != old_start or count < old_count or len(buckets) != len(old_buckets):
            self.stats["resets"] += 1
            if start != old_start and start != 0:
                return count, total, buckets
            return None
        delta = [a - b for a, b in zip(buckets, old_buckets, strict=False)]
        return count - old_count, total - old_total, delta

    # ----------------------------------------------------------- windows
    def _window_for(self, dp: dict) -> _Window | None:
        ts = nanos_to_dt(dp.get("timeUnixNano"))
        ws = window_start(ts, self.window_s)
        if self.closed_before is not None and ws < self.closed_before:
            self.stats["late_points"] += 1
            return None
        w = self.windows.get(ws)
        if w is None:
            w = self.windows[ws] = _Window(ws)
        return w

    def _acc(self, dp: dict, service: str, name: str, kind: str, unit: str, apply) -> None:
        w = self._window_for(dp)
        if w is None:
            return
        self.stats["points"] += 1
        acc = w.metrics.get((service, name))
        if acc is None:
            acc = w.metrics[(service, name)] = _Acc(kind, unit)
        apply(acc)

    def _kpi_targets(self, w: _Window, service: str, dp: dict) -> list[_KpiAcc]:
        attrs = attrs_to_dict(dp.get("attributes"))
        targets = [w.kpis.setdefault((service, "all"), _KpiAcc())]
        if str(attrs.get("span.kind", "")) in REQUEST_KINDS:
            targets.append(w.kpis.setdefault((service, "requests"), _KpiAcc()))
        return targets

    def _kpi_calls(self, service: str, dp: dict, v: float) -> None:
        w = self._window_for(dp)
        if w is None:
            return
        is_error = (
            str(attrs_to_dict(dp.get("attributes")).get("status.code", "")) == "STATUS_CODE_ERROR"
        )
        for t in self._kpi_targets(w, service, dp):
            t.calls += v
            if is_error:
                t.errors += v

    def _kpi_duration(
        self,
        service: str,
        dp: dict,
        unit: str,
        bounds: list[float],
        buckets: list[float],
        count: float,
        total: float,
    ) -> None:
        w = self._window_for(dp)
        if w is None:
            return
        scale = 1000.0 if unit == "s" else 1.0  # store milliseconds
        b = [x * scale for x in bounds]
        for t in self._kpi_targets(w, service, dp):
            t.add_hist(b, buckets, count, total * scale)

    # ------------------------------------------------------------ output
    def pop_closed(self, now: datetime, force: bool = False) -> tuple[list[dict], list[dict]]:
        """Return (metric_docs, kpi_docs) for every window that ended more than grace ago."""
        metric_docs: list[dict] = []
        kpi_docs: list[dict] = []
        width = timedelta(seconds=self.window_s)
        for ws in sorted(self.windows):
            we = ws + width
            if not force and now < we + self.grace:
                continue
            w = self.windows.pop(ws)
            self.closed_before = max(self.closed_before or we, we)
            metric_docs.extend(self._metric_docs(w, we))
            kpi_docs.extend(self._kpi_docs(w, we))
        return metric_docs, kpi_docs

    def _metric_docs(self, w: _Window, we: datetime) -> list[dict]:
        docs = []
        for (service, name), a in w.metrics.items():
            doc: dict[str, Any] = {
                "service": service,
                "metric": name,
                "kind": a.kind,
                "unit": a.unit,
                "window_start": w.start,
                "window_end": we,
                "count": a.count,
                "sum": a.total,
                "avg": a.total / a.count if a.count else None,
                "min": a.min if a.min != math.inf else None,
                "max": a.max if a.max != -math.inf else None,
            }
            if a.kind == "gauge":
                doc["last"] = a.last
            if a.kind == "counter":
                doc["rate_per_s"] = a.total / self.window_s
            if a.kind == "histogram" and a.bounds is not None and a.buckets:
                for label, q in (("p50", 0.5), ("p95", 0.95), ("p99", 0.99)):
                    doc[label] = percentile_from_buckets(a.bounds, a.buckets, q)
            docs.append(doc)
        return docs

    def _kpi_docs(self, w: _Window, we: datetime) -> list[dict]:
        docs = []
        services = {s for s, _ in w.kpis}
        for service in sorted(services):
            k = w.kpis.get((service, "requests"))
            basis = "requests"
            if k is None or (k.calls <= 0 and k.dur_count <= 0):
                k, basis = w.kpis[(service, "all")], "all"
            calls = k.calls if k.calls > 0 else k.dur_count
            doc: dict[str, Any] = {
                "service": service,
                "window_start": w.start,
                "window_end": we,
                "window_s": self.window_s,
                "basis": basis,
                "calls": calls,
                "errors": k.errors,
                "request_rate": calls / self.window_s,
                "error_rate": (k.errors / calls) if calls > 0 else 0.0,
                "avg_ms": (k.dur_sum / k.dur_count) if k.dur_count > 0 else None,
                "p50_ms": None,
                "p95_ms": None,
                "p99_ms": None,
            }
            if k.bounds is not None and k.buckets:
                doc["p50_ms"] = percentile_from_buckets(k.bounds, k.buckets, 0.5)
                doc["p95_ms"] = percentile_from_buckets(k.bounds, k.buckets, 0.95)
                doc["p99_ms"] = percentile_from_buckets(k.bounds, k.buckets, 0.99)
            docs.append(doc)
        return docs
