"""Query deadline, row cap and read-only flag on GraphStore.execute."""

from pathlib import Path

import pytest

from graph_ted_db import (
    CypherError,
    GraphStore,
    QueryDeadlineExceeded,
    ReadOnlyViolation,
    init_graph,
)


def _open(tmp_path: Path, nodes: int = 6) -> GraphStore:
    root = tmp_path / "g"
    init_graph(root, name="limits")
    g = GraphStore.open(root, data_dir=tmp_path / "data")
    for i in range(nodes):
        g.make_node(labels=["Entity"], props={"name": f"n{i}", "group_id": "g1", "rank": i})
    return g


def _count(g: GraphStore) -> int:
    return len(g.execute("MATCH (n) RETURN n"))


def test_defaults_are_unchanged(tmp_path: Path):
    g = _open(tmp_path)
    g.execute("CREATE (:Entity {name: 'new'})")
    assert _count(g) == 7
    assert len(g.execute("MATCH (n:Entity) RETURN n.name AS name")) == 7


def test_max_rows_caps_returned_rows(tmp_path: Path):
    g = _open(tmp_path)
    rows = g.execute("MATCH (n:Entity) RETURN n.rank AS rank ORDER BY rank", max_rows=2)
    assert [r["rank"] for r in rows] == [0, 1]
    assert g.execute("MATCH (n:Entity) RETURN n", max_rows=0) == []
    assert len(g.execute("MATCH (n:Entity) RETURN n", max_rows=100)) == 6


def test_max_rows_applies_after_limit_and_aggregation(tmp_path: Path):
    g = _open(tmp_path)
    rows = g.execute(
        "MATCH (n:Entity) RETURN n.rank AS rank ORDER BY rank DESC LIMIT 4", max_rows=2
    )
    assert [r["rank"] for r in rows] == [5, 4]
    rows = g.execute("MATCH (n:Entity) RETURN count(n) AS c", max_rows=1)
    assert rows == [{"c": 6}]


def test_max_rows_on_union(tmp_path: Path):
    g = _open(tmp_path)
    rows = g.execute(
        "MATCH (n:Entity) RETURN n.rank AS rank UNION ALL MATCH (m:Entity) RETURN m.rank AS rank",
        max_rows=3,
    )
    assert len(rows) == 3


WRITES = [
    "CREATE (:Entity {name: 'x'})",
    "MERGE (n:Entity {name: 'x'})",
    "MATCH (n:Entity) SET n.name = 'y'",
    "MATCH (n:Entity) DELETE n",
    "MATCH (n:Entity) DETACH DELETE n",
    "MATCH (n:Entity) CALL db.create.setNodeVectorProperty(n, 'name_embedding', [1.0, 0.0])",
    "MATCH (n:Entity) RETURN n.rank AS rank UNION ALL CREATE (:Entity {name: 'x'}) RETURN 1 AS rank",
]


@pytest.mark.parametrize("query", WRITES)
def test_read_only_refuses_writes_and_changes_nothing(tmp_path: Path, query: str):
    g = _open(tmp_path)
    before = g.execute("MATCH (n:Entity) RETURN n.name AS name ORDER BY name")
    with pytest.raises(ReadOnlyViolation):
        g.execute(query, read_only=True)
    assert g.execute("MATCH (n:Entity) RETURN n.name AS name ORDER BY name") == before


def test_read_only_allows_reads(tmp_path: Path):
    g = _open(tmp_path)
    rows = g.execute(
        "MATCH (n:Entity {group_id: $g}) RETURN n.name AS name",
        {"g": "g1"},
        read_only=True,
        max_rows=50,
        deadline=5,
    )
    assert len(rows) == 6
    assert issubclass(ReadOnlyViolation, CypherError)


def test_deadline_stops_a_runaway_match(tmp_path: Path):
    g = _open(tmp_path, nodes=60)
    import time

    start = time.monotonic()
    with pytest.raises(QueryDeadlineExceeded):
        g.execute(
            "MATCH (a:Entity) MATCH (b:Entity) MATCH (c:Entity) MATCH (d:Entity) RETURN count(*) AS c",
            read_only=True,
            deadline=0.2,
        )
    assert time.monotonic() - start < 10
    assert issubclass(QueryDeadlineExceeded, CypherError)
    # The store still answers afterwards.
    assert _count(g) == 60


def test_deadline_does_not_stop_a_fast_query(tmp_path: Path):
    g = _open(tmp_path)
    assert len(g.execute("MATCH (n:Entity) RETURN n", deadline=30)) == 6


def test_deadline_rolls_back_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    g = _open(tmp_path)
    import graph_ted_db.engine.executor as ex_mod

    calls = {"n": 0}
    real = ex_mod.time.monotonic

    def fake() -> float:
        calls["n"] += 1
        # Jump far ahead once the query is under way.
        return real() + (1000.0 if calls["n"] > 3 else 0.0)

    monkeypatch.setattr(ex_mod.time, "monotonic", fake)
    with pytest.raises(QueryDeadlineExceeded):
        g.execute("MATCH (n:Entity) SET n.touched = true", deadline=5)
    monkeypatch.undo()
    assert g.execute("MATCH (n:Entity) WHERE n.touched = true RETURN n") == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"deadline": 0},
        {"deadline": -1},
        {"deadline": float("inf")},
        {"deadline": "5"},
        {"deadline": True},
        {"max_rows": -1},
        {"max_rows": 1.5},
        {"max_rows": True},
        {"read_only": "yes"},
    ],
)
def test_bad_limits_are_rejected(tmp_path: Path, kwargs: dict):
    g = _open(tmp_path)
    with pytest.raises((TypeError, ValueError)):
        g.execute("MATCH (n:Entity) RETURN n", **kwargs)
