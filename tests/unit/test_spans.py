from ingestion.spans import ServiceGraph, iter_spans
from tests.unit.helpers import attr, span

SERVER, CLIENT, PRODUCER, CONSUMER = 2, 3, 4, 5


def one(payload):
    docs = list(iter_spans(payload))
    assert len(docs) == 1
    return docs[0]


def test_span_flattening():
    s = one(
        span(
            "cart",
            "b1",
            "a1",
            "GetCart",
            SERVER,
            0,
            12.5,
            status=2,
            attrs=[attr("rpc.service", "oteldemo.CartService"), attr("app.user.id", "u1")],
        )
    )
    assert s["service"] == "cart" and s["kind"] == "SERVER"
    assert s["status_code"] == "ERROR" and s["status_message"] == "boom"
    assert abs(s["duration_ms"] - 12.5) < 0.001
    assert s["parent_span_id"] == "a1"
    assert s["rpc_service"] == "oteldemo.CartService"
    assert s["attributes"]["app.user.id"] == "u1"


def test_edge_when_parent_arrives_first():
    g = ServiceGraph()
    g.add(one(span("frontend", "a1", "", "GET /cart", CLIENT, 0, 30)), now=100)
    g.add(one(span("cart", "b1", "a1", "GetCart", SERVER, 0, 20, status=2)), now=100)
    _, edges, _ = g.drain()
    assert edges == [
        {
            "caller": "frontend",
            "callee": "cart",
            "calls": 1,
            "errors": 1,
            "duration_ms_sum": 20.0,
            "last_seen": 100,
            "last_error": 100,
        }
    ]


def test_edge_when_child_arrives_first():
    g = ServiceGraph()
    g.add(one(span("cart", "b1", "a1", "GetCart", SERVER, 0, 20)), now=100)
    assert "a1" in g.pending
    g.add(one(span("frontend", "a1", "", "GET /cart", CLIENT, 0, 30)), now=101)
    _, edges, _ = g.drain()
    assert [(e["caller"], e["callee"], e["calls"]) for e in edges] == [("frontend", "cart", 1)]
    assert not g.pending


def test_same_service_parent_creates_no_edge():
    g = ServiceGraph()
    g.add(one(span("cart", "a1", "", "outer", SERVER, 0, 30)), now=1)
    g.add(one(span("cart", "b1", "a1", "inner", 1, 0, 10)), now=1)
    _, edges, _ = g.drain()
    assert edges == []


def test_database_and_messaging_dependencies():
    g = ServiceGraph()
    g.add(
        one(span("cart", "c1", "", "HGET", CLIENT, 0, 1, attrs=[attr("db.system", "redis")])), now=1
    )
    g.add(
        one(
            span(
                "checkout",
                "p1",
                "",
                "orders publish",
                PRODUCER,
                0,
                2,
                attrs=[attr("messaging.system", "kafka")],
            )
        ),
        now=1,
    )
    g.add(one(span("accounting", "k1", "p1", "orders process", CONSUMER, 0, 5)), now=1)
    _, edges, deps = g.drain()
    assert {(d["service"], d["key"]) for d in deps} == {
        ("cart", "database:redis"),
        ("checkout", "messaging:kafka"),
    }
    assert [(e["caller"], e["callee"]) for e in edges] == [("checkout", "accounting")]


def test_pending_children_expire_and_cache_is_bounded():
    g = ServiceGraph(cache_size=2, pending_ttl_s=10)
    g.add(one(span("cart", "b1", "missing", "GetCart", SERVER, 0, 1)), now=0)
    g.expire_pending(now=11)
    assert g.dropped_pending == 1 and not g.pending
    for i in range(5):
        g.add(one(span("cart", f"s{i}", "", "x", SERVER, 0, 1)), now=20)
    assert len(g.span_service) == 2
