import pytest

from analysis.graph_tools import rank_root_causes, what_if


def e(a, b, calls=100):
    return {"caller": a, "callee": b, "calls": calls, "errors": 0}


# Shape of the demo: proxy -> frontend -> {checkout, cart, catalog}; checkout -> payment, cart
EDGES = [
    e("load-generator", "frontend-proxy"),
    e("frontend-proxy", "frontend", 1000),
    e("frontend-proxy", "flagd", 50),
    e("frontend", "checkout", 50),
    e("frontend", "cart", 400),
    e("frontend", "product-catalog", 550),
    e("checkout", "payment", 50),
    e("checkout", "cart", 50),
    e("checkout", "email", 50),
]


def test_what_if_payment():
    r = what_if("payment", EDGES)
    by = {i.service: i for i in r.impacted}
    assert [i.service for i in r.impacted] == ["checkout", "frontend", "frontend-proxy"]
    assert by["checkout"].hops == 1 and by["checkout"].share_of_calls == pytest.approx(
        1 / 3, abs=1e-3
    )
    assert by["frontend"].share_of_calls == pytest.approx(0.05)  # 50 of 1000 calls
    assert r.entry_points == ["frontend-proxy"]  # load-generator and flagd are ignored
    assert "load-generator" not in by


def test_what_if_reports_untouched_downstream():
    r = what_if("checkout", EDGES)
    assert r.downstream_unaffected == ["cart", "email", "payment"]


def test_root_cause_is_the_deepest_failure():
    failing = {"frontend": 4.0, "checkout": 6.0, "payment": 9.0}
    ranked = rank_root_causes(failing, EDGES)
    assert [c.service for c in ranked] == ["payment", "checkout", "frontend"]
    top = ranked[0]
    assert top.explains == ["checkout", "frontend"] and top.failing_callees == []
    assert "victim" in ranked[-1].reason


def test_independent_failures_both_rank_as_roots():
    ranked = rank_root_causes({"cart": 5.0, "email": 3.0}, EDGES)
    assert all(not c.failing_callees for c in ranked)
    assert ranked[0].service == "cart"  # same structure: severity breaks the tie


def test_ignored_services_are_skipped():
    ranked = rank_root_causes({"flagd": 50.0, "payment": 3.0}, EDGES)
    assert [c.service for c in ranked] == ["payment"]
