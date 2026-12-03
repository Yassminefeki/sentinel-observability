"""Statistical anomaly detection primitives (pure functions, no I/O)."""

from __future__ import annotations

import math
from collections.abc import Sequence

DEFAULT_MIN_SAMPLES = 30
DEFAULT_MIN_SIGMA = 1e-3
DEFAULT_THRESHOLD = 3.0


def baseline(
    history: Sequence[float], *, min_sigma: float = DEFAULT_MIN_SIGMA
) -> tuple[float, float]:
    """Return (mean, sigma) of `history`, with sigma clamped to at least `min_sigma`."""
    if min_sigma <= 0:
        raise ValueError("min_sigma must be > 0")
    n = len(history)
    if n < 2:
        raise ValueError("need at least 2 points")
    mean = math.fsum(history) / n
    variance = math.fsum((x - mean) ** 2 for x in history) / (n - 1)  # sample variance
    return mean, max(math.sqrt(variance), min_sigma)


def zscore(
    value: float,
    history: Sequence[float],
    *,
    min_samples: int = DEFAULT_MIN_SAMPLES,
    min_sigma: float = DEFAULT_MIN_SIGMA,
) -> float | None:
    """Return the z-score of `value` against `history`, or None during warm-up.

    - Warm-up: if fewer than `min_samples` points are available, no score is returned.
    - Minimum-sigma floor: the standard deviation is clamped to at least `min_sigma`, so a
      perfectly flat history does not produce a division by zero or an infinite score.
    """
    if min_samples < 2:
        raise ValueError("min_samples must be >= 2")
    if min_sigma <= 0:
        raise ValueError("min_sigma must be > 0")
    if len(history) < min_samples:
        return None
    mean, sigma = baseline(history, min_sigma=min_sigma)
    return (value - mean) / sigma


def is_anomaly(
    value: float,
    history: Sequence[float],
    *,
    threshold: float = DEFAULT_THRESHOLD,
    min_samples: int = DEFAULT_MIN_SAMPLES,
    min_sigma: float = DEFAULT_MIN_SIGMA,
) -> bool:
    """True when |z| >= threshold. Always False during warm-up."""
    z = zscore(value, history, min_samples=min_samples, min_sigma=min_sigma)
    return z is not None and abs(z) >= threshold
