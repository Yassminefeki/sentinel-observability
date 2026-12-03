import math

import pytest

from detection.statistical_methods import is_anomaly, zscore

HISTORY = [10.0, 12.0, 11.0, 13.0, 9.0, 10.0, 12.0, 11.0, 10.0, 12.0]


def test_zscore_known_value():
    # mean = 11.0, sum of squared deviations = 14, sample std = sqrt(14 / 9)
    z = zscore(15.0, HISTORY, min_samples=5)
    assert z == pytest.approx((15.0 - 11.0) / math.sqrt(14 / 9))


def test_zscore_returns_none_during_warmup():
    assert zscore(100.0, HISTORY[:4], min_samples=5) is None


def test_zscore_min_sigma_floor_on_flat_history():
    flat = [5.0] * 10
    z = zscore(5.5, flat, min_samples=5, min_sigma=0.1)
    assert z == pytest.approx(5.0)
    assert math.isfinite(z)


def test_zscore_mean_value_is_zero():
    assert zscore(11.0, HISTORY, min_samples=5) == pytest.approx(0.0)


def test_is_anomaly_threshold():
    assert is_anomaly(20.0, HISTORY, min_samples=5)
    assert not is_anomaly(11.5, HISTORY, min_samples=5)
    assert not is_anomaly(1000.0, HISTORY[:3], min_samples=5)  # warm-up


@pytest.mark.parametrize("kwargs", [{"min_samples": 1}, {"min_sigma": 0}])
def test_zscore_rejects_bad_parameters(kwargs):
    with pytest.raises(ValueError):
        zscore(1.0, HISTORY, **kwargs)
