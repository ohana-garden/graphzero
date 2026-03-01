"""Tests for core/state_machine.py — Node orchestrator."""

from config.settings import Settings, load_settings
from core.state_machine import AhupuaaNode, NodeState


def test_node_state_to_sv():
    """NodeState produces a compact mesh-transmittable state-vector."""
    settings = load_settings()
    state = NodeState(settings)
    state.energy_w = 42.0
    sv = state.to_state_vector()

    assert sv["n"] == settings.node.node_id
    assert sv["e"] == 42.0
    assert "t" in sv  # timestamp
    assert len(sv) < 15  # compact


def test_node_boot_without_falkor(monkeypatch):
    """
    Node should boot even without FalkorDB running.
    Operations spill to in-memory queue.
    """
    monkeypatch.setenv("GZ_FALKOR_PORT", "19999")  # unreachable
    monkeypatch.setenv("GZ_RNS_CONFIG_DIR", "/tmp/gz_test_rns")

    settings = load_settings()
    node = AhupuaaNode(settings=settings)
    node.boot()

    # Node should be alive even without FalkorDB
    assert node.graph is not None  # wrapper exists
    assert not node.graph.connected  # but not connected
    assert node.ledger is not None
    assert node.ledger.connected  # always true — memory buffer

    node.shutdown()


def test_strain_ranking_with_neighbors(monkeypatch):
    monkeypatch.setenv("GZ_FALKOR_PORT", "19999")
    monkeypatch.setenv("GZ_RNS_CONFIG_DIR", "/tmp/gz_test_rns2")

    settings = load_settings()
    node = AhupuaaNode(settings=settings)
    node.boot()

    # Simulate neighbors
    node.state.neighbors["healthy"] = {"n": "healthy", "e": 50, "em": 10, "conn": 3, "t": 0}
    node.state.neighbors["strained"] = {"n": "strained", "e": 2, "em": 20, "conn": 0, "t": 0}

    ranking = node.get_strain_ranking()
    assert len(ranking) == 3  # self + 2 neighbors

    node.shutdown()


def test_node_state_full_sv():
    """Full state-vector has all Lagrangian fields."""
    settings = load_settings()
    state = NodeState(settings)
    state.energy_w = 30.0
    state.energy_min_w = 10.0
    fsv = state.full_state_vector()

    assert fsv["node_id"] == settings.node.node_id
    assert fsv["energy_w"] == 30.0
    assert "throughput" in fsv
    assert "conn" in fsv
    assert "ts" in fsv
