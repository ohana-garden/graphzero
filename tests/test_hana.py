"""Tests for core/hana.py — Hana thermodynamic transaction model."""

from core.hana import (
    HanaLedger,
    HanaTransaction,
    TransactionStatus,
    TransactionType,
    compute_hana_cost,
    compute_harvest_cost,
)
from core.kapu import KapuRegistry
from core.temporal_ledger import TemporalLedger


def _healthy_sv():
    return {
        "node_id": "garden-001",
        "energy_w": 50.0, "energy_min_w": 10.0,
        "conn": 3, "throughput": 10.0,
        "fulfillment": 0.8, "unmet": 0.0,
        "broken": 0, "latency": 0.0,
    }


def _strained_sv():
    return {
        "node_id": "boat-001",
        "energy_w": 5.0, "energy_min_w": 20.0,
        "conn": 0, "throughput": 0.0,
        "fulfillment": 0.0, "unmet": 30.0,
        "broken": 3, "latency": 5.0,
    }


def test_cost_natural_flow_cheaper():
    """Transferring from abundance to scarcity should be cheaper."""
    cost_natural = compute_hana_cost(_healthy_sv(), _strained_sv(), 10.0)
    cost_against = compute_hana_cost(_strained_sv(), _healthy_sv(), 10.0)
    assert cost_natural < cost_against


def test_cost_scales_with_quantity():
    """Higher quantity → higher cost."""
    cost_small = compute_hana_cost(_healthy_sv(), _strained_sv(), 1.0)
    cost_large = compute_hana_cost(_healthy_sv(), _strained_sv(), 100.0)
    assert cost_large > cost_small


def test_cost_always_positive():
    """Hana cost is never negative."""
    cost = compute_hana_cost(_healthy_sv(), _strained_sv(), 10.0)
    assert cost >= 0


def test_harvest_cost_abundance_discount():
    """Abundant resources should be cheaper to harvest."""
    cost_scarce = compute_harvest_cost(_healthy_sv(), 10.0, resource_abundance=0.1)
    cost_abundant = compute_harvest_cost(_healthy_sv(), 10.0, resource_abundance=5.0)
    assert cost_abundant < cost_scarce


def test_hana_ledger_propose_transfer():
    """Propose a transfer and check it gets approved."""
    ledger = HanaLedger()
    tx = ledger.propose_transfer(
        source_sv=_healthy_sv(),
        target_sv=_strained_sv(),
        source_node="garden-001",
        target_node="boat-001",
        resource="kalo",
        quantity=10.0,
    )
    assert tx.status == TransactionStatus.APPROVED
    assert tx.hana_cost > 0
    assert tx.resource == "kalo"
    assert ledger.pending_count == 1


def test_hana_ledger_execute():
    """Execute a proposed transfer."""
    ledger = HanaLedger()
    tx = ledger.propose_transfer(
        source_sv=_healthy_sv(),
        target_sv=_strained_sv(),
        source_node="garden-001",
        target_node="boat-001",
        resource="kalo",
        quantity=10.0,
    )
    result = ledger.execute(tx.tx_id)
    assert result is not None
    assert result.status == TransactionStatus.EXECUTED
    assert result.executed_at > 0
    assert ledger.pending_count == 0


def test_hana_ledger_kapu_rejects():
    """Kapu should reject a transfer that drains a crisis node."""
    kapu = KapuRegistry()
    ledger = HanaLedger(kapu_registry=kapu)

    crisis_sv = {
        "node_id": "crisis",
        "energy_w": 5.0, "energy_min_w": 10.0,
        "lagrangian": -2.0,
        "conn": 0, "throughput": 0, "fulfillment": 0,
        "unmet": 0, "broken": 0, "latency": 0,
    }

    tx = ledger.propose_transfer(
        source_sv=crisis_sv,
        target_sv=_healthy_sv(),
        source_node="crisis",
        target_node="garden-001",
        resource="water",
        quantity=5.0,
    )
    # Should be rejected because source is in crisis and has outflow
    assert tx.status == TransactionStatus.REJECTED
    assert "violations" in tx.metadata


def test_hana_propose_harvest():
    """Harvest proposal gets approved with correct Hana cost."""
    ledger = HanaLedger()
    tx = ledger.propose_harvest(
        harvester_sv=_healthy_sv(),
        harvester_node="garden-001",
        resource="kalo",
        quantity=5.0,
        resource_abundance=2.0,
    )
    assert tx.status == TransactionStatus.APPROVED
    assert tx.hana_cost > 0
    assert tx.tx_type == TransactionType.HARVEST


def test_hana_expire_stale():
    """Stale pending transactions get expired."""
    ledger = HanaLedger()
    tx = ledger.propose_transfer(
        source_sv=_healthy_sv(),
        target_sv=_strained_sv(),
        source_node="a",
        target_node="b",
        resource="x",
        quantity=1.0,
    )
    # Force the proposed_at to be old
    ledger._pending[tx.tx_id].proposed_at -= 600
    expired = ledger.expire_stale(max_age_sec=300)
    assert expired == 1
    assert ledger.pending_count == 0


def test_hana_with_temporal_ledger():
    """Executed transactions are logged to the temporal ledger."""
    temporal = TemporalLedger(
        falkor_host="127.0.0.1",
        falkor_port=19999,
        group_id="test",
    )
    ledger = HanaLedger(temporal_ledger=temporal)
    tx = ledger.propose_transfer(
        source_sv=_healthy_sv(),
        target_sv=_strained_sv(),
        source_node="g1",
        target_node="b1",
        resource="fish",
        quantity=5.0,
    )
    ledger.execute(tx.tx_id)

    entries = temporal.query_by_type("transfer")
    assert len(entries) == 1
    assert entries[0].resource == "fish"
    temporal.close()
