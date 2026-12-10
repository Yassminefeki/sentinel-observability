"""Statistical anomaly detection primitives (pure functions, no I/O)."""

from __future__ import annotations

import math
from collections.abc import Sequence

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
