"""Tests for newly wired integrations:
- Hana ↔ Inventory (debit/credit on execute)
- Agent Zero ↔ EscalationManager
- MonitorServer new endpoints
- Settings MonitorConfig
"""

from core.hana import HanaLedger, TransactionStatus, TransactionType
from core.inventory import Inventory
from core.kapu import KapuRegistry
from core.temporal_ledger import TemporalLedger
from core.kuleana import EscalationManager, ESCALATION_CHAIN
from config.settings import load_settings, MonitorConfig
from agents.agent_zero import AgentZero, AgentConfig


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


# ── Hana ↔ Inventory ─────────────────────────────────────────────


def test_hana_execute_withdraws_from_source():
    """Executing a transfer should withdraw from source inventory."""
    src_inv = Inventory("garden-001")
    src_inv.register("kalo", initial_qty=100.0, capacity=500.0)

    ledger = HanaLedger(inventories={"garden-001": src_inv})
    tx = ledger.propose_transfer(
        source_sv=_healthy_sv(),
        target_sv=_strained_sv(),
        source_node="garden-001",
        target_node="boat-001",
        resource="kalo",
        quantity=10.0,
    )
    assert tx.status == TransactionStatus.APPROVED
    ledger.execute(tx.tx_id)
    assert src_inv.get("kalo") == 90.0


def test_hana_execute_deposits_to_target():
    """Executing a transfer should deposit into target inventory."""
    dst_inv = Inventory("boat-001")
    dst_inv.register("kalo", initial_qty=5.0, capacity=200.0)

    ledger = HanaLedger(inventories={"boat-001": dst_inv})
    tx = ledger.propose_transfer(
        source_sv=_healthy_sv(),
        target_sv=_strained_sv(),
        source_node="garden-001",
        target_node="boat-001",
        resource="kalo",
        quantity=10.0,
    )
    ledger.execute(tx.tx_id)
    assert dst_inv.get("kalo") == 15.0


def test_hana_execute_both_inventories():
    """Both source and target inventories update on transfer execute."""
    src_inv = Inventory("garden-001")
    src_inv.register("wai", initial_qty=200.0, capacity=1000.0)
    dst_inv = Inventory("boat-001")
    dst_inv.register("wai", initial_qty=30.0, capacity=100.0)

    ledger = HanaLedger(inventories={
        "garden-001": src_inv,
        "boat-001": dst_inv,
    })
    tx = ledger.propose_transfer(
        source_sv=_healthy_sv(),
        target_sv=_strained_sv(),
        source_node="garden-001",
        target_node="boat-001",
        resource="wai",
        quantity=25.0,
    )
    ledger.execute(tx.tx_id)
    assert src_inv.get("wai") == 175.0
    assert dst_inv.get("wai") == 55.0


def test_hana_harvest_deposits_to_harvester():
    """Harvest execute should deposit into harvester's inventory."""
    inv = Inventory("garden-001")
    inv.register("kalo", initial_qty=50.0, capacity=500.0)

    ledger = HanaLedger(inventories={"garden-001": inv})
    tx = ledger.propose_harvest(
        harvester_sv=_healthy_sv(),
        harvester_node="garden-001",
        resource="kalo",
        quantity=20.0,
        resource_abundance=2.0,
    )
    ledger.execute(tx.tx_id)
    assert inv.get("kalo") == 70.0


def test_hana_register_inventory():
    """register_inventory adds to the inventory map."""
    ledger = HanaLedger()
    inv = Inventory("harbor-001")
    ledger.register_inventory("harbor-001", inv)
    assert "harbor-001" in ledger._inventories


# ── Agent Zero ↔ EscalationManager ───────────────────────────────


def test_agent_has_escalation_manager():
    """Agent Zero should have an escalation manager."""
    kapu = KapuRegistry()
    agent = AgentZero(node_id="test-001", kapu=kapu)
    assert agent.escalation_manager is not None
    assert agent.escalation_manager.active_count == 0


def test_agent_escalation_on_strain():
    """Agent escalation should activate when processing strained nodes."""
    kapu = KapuRegistry()
    agent = AgentZero(
        node_id="garden-001",
        kapu=kapu,
        config=AgentConfig(strain_threshold=-0.5, max_active_dags=10),
    )
    # Set local state
    agent.set_local_state(_healthy_sv())

    # Send a deeply strained SV to trigger escalation
    strained = {
        "n": "boat-001",
        "e": 2.0,
        "em": 20.0,
        "conn": 0,
        "L": -4.0,
        "t": __import__("time").time(),
    }
    agent.on_state_vector(strained, "boat-001")

    # Escalation should have been created
    assert agent.escalation_manager.active_count >= 1


def test_agent_escalation_auto_resolve():
    """Agent should auto-resolve crises when strain clears."""
    kapu = KapuRegistry()
    agent = AgentZero(
        node_id="garden-001",
        kapu=kapu,
        config=AgentConfig(strain_threshold=-0.5, max_active_dags=10),
    )
    agent.set_local_state(_healthy_sv())

    # Trigger a crisis
    strained = {
        "n": "boat-001", "e": 2.0, "em": 20.0,
        "conn": 0, "L": -4.0, "t": __import__("time").time(),
    }
    agent.on_state_vector(strained, "boat-001")
    assert agent.escalation_manager.active_count >= 1

    # Now send a healthy SV — crisis should resolve
    recovered = {
        "n": "boat-001", "e": 50.0, "em": 10.0,
        "conn": 3, "L": 2.0, "t": __import__("time").time(),
    }
    agent.on_state_vector(recovered, "boat-001")
    # The crisis for boat-001 should be resolved
    active_crises = [
        e for e in agent.escalation_manager.get_active()
        if e.crisis_node == "boat-001"
    ]
    assert len(active_crises) == 0


# ── Settings MonitorConfig ───────────────────────────────────────


def test_monitor_config_defaults():
    """MonitorConfig should have sensible defaults."""
    cfg = MonitorConfig()
    assert cfg.enabled is True
    assert cfg.host == "0.0.0.0"
    assert cfg.port == 8080


def test_settings_has_monitor():
    """Settings should include monitor config."""
    settings = load_settings()
    assert hasattr(settings, "monitor")
    assert settings.monitor.port == 8080


# ── Inventory init order ─────────────────────────────────────────


def test_inventory_init_order():
    """_slots should exist before _load_from_graph is called."""
    # If this doesn't crash, the init order is correct
    inv = Inventory("test-node")
    assert inv._slots == {}
    assert inv.total_resources == 0.0
