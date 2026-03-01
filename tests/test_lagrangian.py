"""Tests for core/lagrangian.py"""

from core.lagrangian import (
    KineticMetrics,
    PotentialMetrics,
    compute_kinetic,
    compute_potential,
    extract_kinetic,
    extract_potential,
    lagrangian,
    rank_by_strain,
    subgraph_lagrangian,
)


def test_healthy_node_positive_L():
    """A node with surplus energy and connectivity should have L > 0."""
    sv = {
        "node_id": "garden-001",
        "throughput": 10.0,
        "conn": 3,
        "energy_w": 50.0,
        "energy_min_w": 10.0,
        "fulfillment": 0.8,
        "unmet": 0.0,
        "broken": 0,
        "latency": 0.0,
    }
    L = lagrangian(sv)
    assert L > 0, f"Healthy node should have positive L, got {L}"


def test_strained_node_negative_L():
    """A node with high unmet demand and no energy should have L < 0."""
    sv = {
        "node_id": "boat-001",
        "throughput": 0.0,
        "conn": 0,
        "energy_w": 2.0,
        "energy_min_w": 20.0,
        "fulfillment": 0.0,
        "unmet": 50.0,
        "broken": 3,
        "latency": 5.0,
    }
    L = lagrangian(sv)
    assert L < 0, f"Strained node should have negative L, got {L}"


def test_empty_sv_returns_zero():
    """An empty state-vector should produce L = 0."""
    L = lagrangian({})
    assert L == 0.0


def test_extract_kinetic_missing_keys():
    """Missing keys default to 0, no crash."""
    km = extract_kinetic({"node_id": "x"})
    assert km.resource_throughput == 0.0
    assert km.energy_surplus_w == 0.0


def test_extract_potential_missing_keys():
    pm = extract_potential({})
    assert pm.unmet_demand == 0.0


def test_rank_by_strain():
    svs = [
        {"node_id": "a", "throughput": 10, "conn": 3, "energy_w": 50, "energy_min_w": 10,
         "fulfillment": 0.9, "unmet": 0, "broken": 0, "latency": 0},
        {"node_id": "b", "throughput": 0, "conn": 0, "energy_w": 2, "energy_min_w": 20,
         "fulfillment": 0, "unmet": 30, "broken": 2, "latency": 3},
    ]
    ranked = rank_by_strain(svs)
    assert ranked[0][0] == "b"  # most strained first
    assert ranked[1][0] == "a"


def test_subgraph_lagrangian_empty():
    assert subgraph_lagrangian([]) == 0.0


def test_weights_affect_output():
    sv = {
        "node_id": "x",
        "throughput": 5, "conn": 2, "energy_w": 30, "energy_min_w": 10,
        "fulfillment": 0.5, "unmet": 5, "broken": 1, "latency": 1,
    }
    L_default = lagrangian(sv)
    L_high_strain = lagrangian(sv, strain_weight=5.0)
    assert L_high_strain < L_default  # higher strain weight → lower L
