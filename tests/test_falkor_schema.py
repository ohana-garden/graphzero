"""
Tests for core/falkor_schema.py

These tests verify resilience behaviour WITHOUT requiring a running
FalkorDB instance — the in-memory spill-queue path must work when
the graph database is completely offline.
"""

from core.falkor_schema import FalkorGraph, SpillQueue


def test_spill_queue_basic():
    """SpillQueue stores and retrieves operations."""
    q = SpillQueue(max_size=100)
    assert q.empty
    q.push("MATCH (n) RETURN n", {"key": "val"})
    assert q.size == 1
    assert not q.empty

    batch = q.pop_batch(10)
    assert len(batch) == 1
    assert batch[0].cypher == "MATCH (n) RETURN n"
    assert batch[0].params == {"key": "val"}
    assert q.empty


def test_spill_queue_bounded():
    """SpillQueue drops oldest entries when full (circuit breaker)."""
    q = SpillQueue(max_size=3)
    for i in range(5):
        q.push(f"Q{i}", {"i": i})
    assert q.size == 3
    batch = q.pop_batch(10)
    # Should have the 3 most recent
    assert batch[0].cypher == "Q2"
    assert batch[2].cypher == "Q4"


def test_spill_queue_requeue():
    """Failed ops can be put back at the front."""
    q = SpillQueue(max_size=100)
    q.push("Q1", {})
    q.push("Q2", {})
    batch = q.pop_batch(10)
    assert q.empty
    q.requeue(batch)
    assert q.size == 2
    second_batch = q.pop_batch(1)
    assert second_batch[0].cypher == "Q1"


def test_offline_query_spills():
    """When FalkorDB is unreachable, queries spill to in-memory queue."""
    fg = FalkorGraph(
        host="127.0.0.1",
        port=19999,  # intentionally wrong port
    )
    assert not fg.connected

    fg.upsert_node(
        label="Garden",
        node_id="garden-001",
        name="Waipi'o Test Garden",
        lat=20.12,
        lon=-155.59,
        role_tensor="mauka-kalo",
        energy_w=45.0,
    )

    assert fg.spill_queue_size == 1


def test_upsert_proximity_spills_offline():
    """Proximity edge upserts spill when offline."""
    fg = FalkorGraph(host="127.0.0.1", port=19999)
    fg.upsert_proximity("boat-01", "harbor-01", rssi=-62.5)
    assert fg.spill_queue_size == 1


def test_drain_noop_when_offline():
    """drain_spill_queue returns 0 when DB is still unreachable."""
    fg = FalkorGraph(host="127.0.0.1", port=19999)
    assert fg.drain_spill_queue() == 0


def test_get_all_nodes_empty_offline():
    """get_all_nodes returns empty list when offline."""
    fg = FalkorGraph(host="127.0.0.1", port=19999)
    assert fg.get_all_nodes() == []


def test_get_supply_chains_empty_offline():
    """get_supply_chains returns empty list when offline."""
    fg = FalkorGraph(host="127.0.0.1", port=19999)
    assert fg.get_supply_chains() == []
