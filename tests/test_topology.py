"""Tests for agents/topology.py — Runtime DAG topologies."""

from agents.topology import (
    DAGExecutor,
    DAGTopology,
    TaskNode,
    TaskStatus,
    TaskType,
    TopologyCompiler,
)
from core.kapu import KapuRegistry


def test_linear_dag_execution():
    """A simple A→B→C DAG executes in order."""
    dag = DAGTopology(name="test_linear")

    a = TaskNode(name="step_a", executor=lambda ctx: {"a_done": True})
    b = TaskNode(name="step_b", dependencies=[a.task_id],
                 executor=lambda ctx: {"b_done": ctx.get("a_done", False)})
    c = TaskNode(name="step_c", dependencies=[b.task_id],
                 executor=lambda ctx: {"c_done": ctx.get("b_done", False)})

    dag.add_node(a)
    dag.add_node(b)
    dag.add_node(c)

    executor = DAGExecutor()
    result = executor.execute(dag)

    assert result.is_complete
    assert not result.has_failures
    assert result.context.get("c_done") is True


def test_parallel_dag_execution():
    """Two independent tasks followed by a join."""
    dag = DAGTopology(name="test_parallel")

    a = TaskNode(name="branch_a", executor=lambda ctx: {"val_a": 10})
    b = TaskNode(name="branch_b", executor=lambda ctx: {"val_b": 20})
    join = TaskNode(
        name="join",
        dependencies=[a.task_id, b.task_id],
        executor=lambda ctx: {"total": ctx.get("val_a", 0) + ctx.get("val_b", 0)},
    )

    dag.add_node(a)
    dag.add_node(b)
    dag.add_node(join)

    result = DAGExecutor().execute(dag)
    assert result.is_complete
    assert result.context["total"] == 30


def test_task_failure_stops_dependents():
    """If a task fails, its dependents should not run."""
    dag = DAGTopology(name="test_failure")

    def explode(ctx):
        raise RuntimeError("boom")

    a = TaskNode(name="fail_task", executor=explode)
    b = TaskNode(name="blocked_task", dependencies=[a.task_id],
                 executor=lambda ctx: {"should_not_run": True})

    dag.add_node(a)
    dag.add_node(b)

    result = DAGExecutor().execute(dag)
    assert not result.is_complete
    assert result.has_failures
    assert b.status == TaskStatus.PENDING  # never ran


def test_kapu_veto_on_act_task():
    """An ACT task should be vetoed if Kapu check fails."""
    kapu = KapuRegistry()
    dag = DAGTopology(name="test_kapu_veto")
    dag.context = {
        "current_sv": {"energy_w": 8.0, "energy_min_w": 10.0},
        "proposed_change": {"energy_delta_w": -5.0},
    }

    act = TaskNode(
        task_type=TaskType.ACT,
        name="dangerous_action",
        executor=lambda ctx: {"acted": True},
    )
    dag.add_node(act)

    result = DAGExecutor(kapu_registry=kapu).execute(dag)
    assert act.status == TaskStatus.VETOED


def test_compiler_resource_route():
    compiler = TopologyCompiler()
    dag = compiler.compile_resource_route("garden-001", "harbor-001", "kalo", 10.0)
    assert len(dag.nodes) == 4
    assert dag.context["resource"] == "kalo"


def test_compiler_emergency():
    compiler = TopologyCompiler()
    dag = compiler.compile_emergency_response("boat-001", "power_failure")
    assert len(dag.nodes) == 4
    assert "crisis" in dag.trigger
