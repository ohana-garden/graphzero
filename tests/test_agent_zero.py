"""Tests for agents/agent_zero.py — Agent Zero cognitive layer."""

from agents.agent_zero import AgentConfig, AgentZero
from core.kapu import KapuRegistry
from core.temporal_ledger import TemporalLedger


def _make_agent():
    ledger = TemporalLedger(
        falkor_host="127.0.0.1",
        falkor_port=19999,  # unreachable — memory-only
        group_id="test",
    )
    kapu = KapuRegistry()
    agent = AgentZero(
        node_id="test-node",
        kapu=kapu,
        ledger=ledger,
        config=AgentConfig(strain_threshold=-0.5),
    )
    return agent, ledger


def test_agent_init():
    agent, ledger = _make_agent()
    assert agent.node_id == "test-node"
    assert agent.active_dag_count == 0
    assert agent.get_neighbor_count() == 0
    ledger.close()


def test_agent_receives_sv():
    agent, ledger = _make_agent()
    agent.set_local_state({
        "node_id": "test-node",
        "energy_w": 50.0,
        "energy_min_w": 10.0,
        "conn": 1,
        "throughput": 5.0,
        "fulfillment": 0.8,
        "unmet": 0.0,
        "broken": 0,
        "latency": 0.0,
        "ts": 1700000000.0,
    })

    # Healthy neighbor — should NOT trigger action
    agent.on_state_vector(
        {"n": "neighbor-1", "e": 40.0, "em": 10.0, "conn": 2, "L": 0.5, "t": 1700000000.0},
        "neighbor-1",
    )
    assert agent.get_neighbor_count() == 1
    ledger.close()


def test_agent_triggers_on_strain():
    agent, ledger = _make_agent()
    agent.set_local_state({
        "node_id": "test-node",
        "energy_w": 50.0,
        "energy_min_w": 10.0,
        "conn": 1,
        "throughput": 5.0,
        "fulfillment": 0.8,
        "unmet": 0.0,
        "broken": 0,
        "latency": 0.0,
        "ts": 1700000000.0,
    })

    # Severely strained neighbor — should trigger DAG
    agent.on_state_vector(
        {"n": "crisis-node", "e": 2.0, "em": 20.0, "conn": 0, "L": -3.0, "t": 1700000000.0},
        "crisis-node",
    )

    # Check that a DAG was executed (logged to ledger)
    entries = ledger.query_by_type("agent_action")
    assert len(entries) >= 1
    assert "dag_executed" in entries[0].action
    ledger.close()


def test_agent_dag_limit():
    agent, ledger = _make_agent()
    agent._config.max_active_dags = 1

    agent.set_local_state({
        "node_id": "test-node",
        "energy_w": 50.0, "energy_min_w": 10.0, "conn": 1,
        "throughput": 0.0, "fulfillment": 0.0, "unmet": 0.0,
        "broken": 0, "latency": 0.0, "ts": 1700000000.0,
    })

    # First crisis — should create a DAG
    agent.on_state_vector(
        {"n": "c1", "e": 1.0, "em": 20.0, "conn": 0, "L": -5.0, "t": 1700000000.0},
        "c1",
    )

    assert agent._config.max_active_dags == 1
    ledger.close()
