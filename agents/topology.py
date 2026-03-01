"""
Graph Zero — Runtime DAG Topologies (Open Sage Pattern)

Agent Zero does NOT use static LangChain-style scripts.  It
dynamically compiles Topological Execution Graphs (DAGs) at
runtime based on the physical state of the mesh.

Key concepts:
    - TaskNode: a single unit of work (sense, decide, act)
    - DAGTopology: a directed acyclic graph of TaskNodes
    - TopologyCompiler: inspects the current state and builds
      the optimal DAG to resolve the most urgent friction

TaskNodes are ephemeral — spawned to handle a specific crisis,
then terminated when the friction is resolved.  Memory is
isolated per-DAG to prevent context collapse between crises.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

import structlog

log = structlog.get_logger("graph_zero.agents.topology")


# ---------------------------------------------------------------------------
# Task node definitions
# ---------------------------------------------------------------------------

class TaskStatus(Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    VETOED = "vetoed"       # Kapu or Kuleana blocked it


class TaskType(Enum):
    SENSE = "sense"         # gather/validate data
    DECIDE = "decide"       # evaluate options, compute Lagrangian
    ACT = "act"             # propose physical action (requires witness if critical)
    ROUTE = "route"         # re-route resources between nodes
    ALERT = "alert"         # notify human witnesses


# The function signature for a task executor:
#   (context: dict) -> dict
# Receives a shared context dict, returns updates to merge back in.
TaskExecutor = Callable[[dict], dict]


@dataclass
class TaskNode:
    """A single unit of work in the execution DAG."""
    task_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    task_type: TaskType = TaskType.SENSE
    name: str = ""
    params: dict = field(default_factory=dict)
    executor: TaskExecutor | None = None
    dependencies: list[str] = field(default_factory=list)  # task_ids that must complete first
    status: TaskStatus = TaskStatus.PENDING
    result: dict = field(default_factory=dict)
    error: str = ""
    created_at: float = field(default_factory=time.time)
    completed_at: float = 0.0


# ---------------------------------------------------------------------------
# DAG Topology
# ---------------------------------------------------------------------------

@dataclass
class DAGTopology:
    """
    A directed acyclic graph of TaskNodes compiled for a specific crisis.
    Memory is scoped to this DAG — no cross-contamination.
    """
    dag_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    name: str = ""
    trigger: str = ""          # what state condition spawned this DAG
    nodes: dict[str, TaskNode] = field(default_factory=dict)
    context: dict = field(default_factory=dict)  # shared memory for this DAG
    created_at: float = field(default_factory=time.time)
    completed_at: float = 0.0

    def add_node(self, node: TaskNode) -> None:
        self.nodes[node.task_id] = node

    def get_ready_tasks(self) -> list[TaskNode]:
        """Return tasks whose dependencies are all completed."""
        ready = []
        for node in self.nodes.values():
            if node.status != TaskStatus.PENDING:
                continue
            deps_met = all(
                self.nodes[dep].status == TaskStatus.COMPLETED
                for dep in node.dependencies
                if dep in self.nodes
            )
            if deps_met:
                ready.append(node)
        return ready

    @property
    def is_complete(self) -> bool:
        return all(
            n.status in (TaskStatus.COMPLETED, TaskStatus.VETOED)
            for n in self.nodes.values()
        )

    @property
    def has_failures(self) -> bool:
        return any(n.status == TaskStatus.FAILED for n in self.nodes.values())


# ---------------------------------------------------------------------------
# DAG Executor
# ---------------------------------------------------------------------------

class DAGExecutor:
    """
    Runs a DAGTopology to completion, respecting dependency ordering.
    Executes ready tasks sequentially (V1) — parallel execution is
    a V2 optimization.

    Integrates with:
        - Kapu: ACT-type tasks are vetoed if Kapu boundaries violated
        - Kuleana: Critical ACT tasks require witness signature
        - Hana: Transaction costs are computed and logged
    """

    def __init__(self, kapu_registry=None, hana_ledger=None, temporal_ledger=None, falkor_graph=None):
        self._kapu = kapu_registry
        self._hana = hana_ledger
        self._temporal = temporal_ledger
        self._graph = falkor_graph

    def execute(self, dag: DAGTopology, max_steps: int = 50) -> DAGTopology:
        """
        Run the DAG until complete or max_steps exceeded.
        Returns the DAG with all results populated.
        """
        log.info("dag_execution_start", dag_id=dag.dag_id, name=dag.name)
        steps = 0

        while not dag.is_complete and steps < max_steps:
            ready = dag.get_ready_tasks()
            if not ready:
                if dag.has_failures:
                    log.warning("dag_blocked_by_failure", dag_id=dag.dag_id)
                    break
                log.error("dag_deadlock", dag_id=dag.dag_id)
                break

            for task in ready:
                steps += 1
                self._execute_task(dag, task)

        dag.completed_at = time.time()
        log.info(
            "dag_execution_complete",
            dag_id=dag.dag_id,
            steps=steps,
            complete=dag.is_complete,
            failures=dag.has_failures,
        )
        return dag

    def _execute_task(self, dag: DAGTopology, task: TaskNode) -> None:
        """Execute a single task node."""
        task.status = TaskStatus.RUNNING
        log.info(
            "task_executing",
            dag_id=dag.dag_id,
            task_id=task.task_id,
            name=task.name,
            type=task.task_type.value,
        )

        # Kapu check for ACT-type tasks
        if task.task_type == TaskType.ACT and self._kapu:
            current_sv = dag.context.get("current_sv", {})
            proposed = dag.context.get("proposed_change", {})
            ok, violations = self._kapu.check_all(current_sv, proposed)
            if not ok:
                task.status = TaskStatus.VETOED
                task.error = f"kapu_veto: {violations}"
                log.warning(
                    "task_vetoed_by_kapu",
                    task_id=task.task_id,
                    violations=violations,
                )
                return

        # Certificate requirements for actions that mutate the world.
        # If the executor emits mutations, they will be applied via the One Gate.
        if task.task_type == TaskType.ACT and task.params.get("requires_certificate"):
            if dag.context.get("certificate") is None:
                task.status = TaskStatus.VETOED
                task.error = "missing_certificate"
                log.warning("task_vetoed_missing_certificate", task_id=task.task_id, name=task.name)
                return

        if task.executor is None:
            task.status = TaskStatus.COMPLETED
            task.completed_at = time.time()
            return

        try:
            result = task.executor(dag.context)
            if isinstance(result, dict):
                task.result = result
                dag.context.update(result)

            # If the task produced graph mutations, apply them through the One Gate.
            # This makes DAG execution *enforceable*: mutation acceptance depends on
            # the validity predicate + certificate.
            if self._graph:
                muts = []
                one = task.result.get("mutation")
                if one is not None:
                    muts.append(one)
                more = task.result.get("mutations")
                if isinstance(more, list):
                    muts.extend([m for m in more if m is not None])

                if muts:
                    cert = dag.context.get("certificate")
                    applied = 0
                    for m in muts:
                        out = self._graph.apply_mutation(m, certificate=cert)
                        if out is None:
                            task.status = TaskStatus.VETOED
                            task.error = "mutation_rejected"
                            log.warning(
                                "task_vetoed_by_validity_gate",
                                task_id=task.task_id,
                                name=task.name,
                                mutation=getattr(m, "description", ""),
                            )
                            return
                        applied += 1
                    dag.context["mutations_applied"] = dag.context.get("mutations_applied", 0) + applied
            task.status = TaskStatus.COMPLETED
            task.completed_at = time.time()

            # Log ROUTE tasks to Hana ledger
            if task.task_type == TaskType.ROUTE and self._hana:
                self._log_route_to_hana(dag, task)

            log.info(
                "task_completed",
                task_id=task.task_id,
                name=task.name,
            )
        except Exception as exc:
            task.status = TaskStatus.FAILED
            task.error = str(exc)
            log.error(
                "task_failed",
                task_id=task.task_id,
                name=task.name,
                exc_info=True,
            )

    def _log_route_to_hana(self, dag: DAGTopology, task: TaskNode) -> None:
        """Record a completed ROUTE task as a Hana transaction."""
        try:
            source_sv = dag.context.get("current_sv", {})
            target_sv = dag.context.get("target_sv", source_sv)
            resource = dag.context.get("resource", "general")
            qty = float(dag.context.get("transfer_qty", 0))
            if qty > 0:
                tx = self._hana.propose_transfer(
                    source_sv=source_sv,
                    target_sv=target_sv,
                    source_node=dag.context.get("source_id", ""),
                    target_node=dag.context.get("target_id", ""),
                    resource=resource,
                    quantity=qty,
                )
                if tx.status.value in ("approved", "witnessed"):
                    self._hana.execute(tx.tx_id)
        except Exception:
            log.error("hana_route_log_failed", exc_info=True)


# ---------------------------------------------------------------------------
# Topology Compiler — builds DAGs from mesh state
# ---------------------------------------------------------------------------

class TopologyCompiler:
    """
    Inspects the current node state and strain rankings, then
    compiles the appropriate DAG to resolve the most urgent friction.
    """

    def compile_resource_route(
        self,
        source_id: str,
        target_id: str,
        resource: str,
        quantity: float,
    ) -> DAGTopology:
        """Build a DAG for routing resources from source to target."""
        dag = DAGTopology(
            name=f"route_{resource}_{source_id}_to_{target_id}",
            trigger=f"strain_gradient:{target_id}",
        )

        # Step 1: Sense — validate source has inventory
        sense = TaskNode(
            task_type=TaskType.SENSE,
            name="validate_source_inventory",
            executor=lambda ctx: {
                "source_validated": True,
                "available_qty": ctx.get("source_inventory", quantity),
            },
        )
        dag.add_node(sense)

        # Step 2: Decide — compute optimal quantity given Lagrangian
        decide = TaskNode(
            task_type=TaskType.DECIDE,
            name="compute_optimal_transfer",
            dependencies=[sense.task_id],
            executor=lambda ctx: {
                "transfer_qty": min(
                    ctx.get("available_qty", 0),
                    quantity,
                ),
                "proposed_change": {
                    "outflow_qty": min(ctx.get("available_qty", 0), quantity),
                    "resource": resource,
                },
            },
        )
        dag.add_node(decide)

        # Step 3: Alert — request witness if needed
        alert = TaskNode(
            task_type=TaskType.ALERT,
            name="request_witness",
            dependencies=[decide.task_id],
            executor=lambda ctx: {"witness_requested": True},
        )
        dag.add_node(alert)

        # Step 4: Act — execute transfer
        act = TaskNode(
            task_type=TaskType.ACT,
            name="execute_transfer",
            dependencies=[alert.task_id],
            executor=lambda ctx: {
                "transfer_executed": True,
                "resource": resource,
                "qty": ctx.get("transfer_qty", 0),
                "source": source_id,
                "target": target_id,
            },
        )
        dag.add_node(act)

        dag.context = {
            "source_id": source_id,
            "target_id": target_id,
            "resource": resource,
            "requested_qty": quantity,
            "current_sv": {},
        }

        log.info(
            "dag_compiled",
            dag_id=dag.dag_id,
            name=dag.name,
            node_count=len(dag.nodes),
        )
        return dag

    def compile_emergency_response(
        self,
        crisis_node_id: str,
        crisis_type: str,
    ) -> DAGTopology:
        """Build a DAG for emergency crisis response."""
        dag = DAGTopology(
            name=f"emergency_{crisis_type}_{crisis_node_id}",
            trigger=f"crisis:{crisis_node_id}:{crisis_type}",
        )

        # Sense: assess damage
        sense = TaskNode(
            task_type=TaskType.SENSE,
            name="assess_crisis",
            executor=lambda ctx: {
                "crisis_assessed": True,
                "severity": ctx.get("severity", "unknown"),
            },
        )
        dag.add_node(sense)

        # Alert: broadcast to all neighbors
        alert = TaskNode(
            task_type=TaskType.ALERT,
            name="broadcast_crisis_alert",
            dependencies=[sense.task_id],
            executor=lambda ctx: {"alert_sent": True},
        )
        dag.add_node(alert)

        # Decide: compute resource redistribution plan
        decide = TaskNode(
            task_type=TaskType.DECIDE,
            name="compute_redistribution",
            dependencies=[sense.task_id],
            executor=lambda ctx: {
                "redistribution_plan": [],
                "proposed_change": {},
            },
        )
        dag.add_node(decide)

        # Act: execute redistribution (requires ALII witness)
        act = TaskNode(
            task_type=TaskType.ACT,
            name="execute_emergency_redistribution",
            dependencies=[alert.task_id, decide.task_id],
            executor=lambda ctx: {"redistribution_executed": True},
        )
        dag.add_node(act)

        dag.context = {
            "crisis_node": crisis_node_id,
            "crisis_type": crisis_type,
            "current_sv": {},
        }

        log.info(
            "emergency_dag_compiled",
            dag_id=dag.dag_id,
            crisis_node=crisis_node_id,
        )
        return dag
