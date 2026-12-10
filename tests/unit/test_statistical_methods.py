import math

import pytest

from detection.statistical_methods import baseline

HISTORY = [10.0, 12.0, 11.0, 13.0, 9.0, 10.0, 12.0, 11.0, 10.0, 12.0]


def test_baseline_known_values():
    # mean = 11.0, sum of squared deviations = 14, sample std = sqrt(14 / 9)
    mean, sigma = baseline(HISTORY)
    assert mean == pytest.approx(11.0)
    assert sigma == pytest.approx(math.sqrt(14 / 9))


def test_baseline_min_sigma_floor_on_flat_history():
    mean, sigma = baseline([5.0] * 10, min_sigma=0.1)
    assert (mean, sigma) == (5.0, 0.1)


@pytest.mark.parametrize(("history", "kwargs"), [([1.0], {}), (HISTORY, {"min_sigma": 0})])
def test_baseline_rejects_bad_input(history, kwargs):
    with pytest.raises(ValueError):
        baseline(history, **kwargs)
