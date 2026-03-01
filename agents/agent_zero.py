"""
Graph Zero — Agent Zero (The Cognitive Layer)

The top-level autonomous agent that lives on each Ahupua'a node.
It observes state-vectors arriving from the mesh, computes the
Lagrangian gradient, compiles runtime DAGs to resolve friction,
and evolves its own routing algorithms via AST mutation.

Agent Zero does NOT use an LLM for decision-making (no broadband).
All intelligence is local: Lagrangian physics + DAG topologies +
AST evolution + Hana transactions.

Lifecycle:
    1. Attached to an AhupuaaNode via node.set_agent(agent)
    2. on_state_vector() is called by the node's mesh delivery callback
    3. Agent evaluates the strain gradient and decides whether to act
    4. If action needed, compiles a DAG and executes it
    5. Evolved routing weights score candidate actions
    6. Results are logged to the temporal ledger
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable

import structlog

from agents.evolve import (
    ROUTING_WEIGHT_SEED,
    EvolutionEngine,
    EvolutionResult,
    source_to_genome,
)
from agents.topology import (
    DAGExecutor,
    DAGTopology,
    TopologyCompiler,
)
from agents.graph_agent import GraphAgentRuntime
from core.falkor_schema import FalkorGraph
from core.kapu import KapuRegistry
from core.kuleana import EscalationManager, Proposal, Role, SigningKey, VerifyKey, verify_witness
from core.lagrangian import lagrangian, rank_by_strain
from core.temporal_ledger import LedgerEntry, TemporalLedger

log = structlog.get_logger("graph_zero.agents.agent_zero")


# ---------------------------------------------------------------------------
# Agent configuration
# ---------------------------------------------------------------------------

@dataclass
class AgentConfig:
    strain_threshold: float = -0.5    # L below this triggers action
    evolve_interval_sec: float = 3600.0  # run evolution every hour
    max_active_dags: int = 4
    max_dag_depth: int = 8


# ---------------------------------------------------------------------------
# Agent Zero
# ---------------------------------------------------------------------------

class AgentZero:
    """
    The autonomous decision-making agent for a single node.
    """

    def __init__(
        self,
        node_id: str,
        kapu: KapuRegistry,
        ledger: TemporalLedger | None = None,
        falkor_graph: FalkorGraph | None = None,
        graph_agent_id: str | None = None,
        config: AgentConfig | None = None,
    ):
        self.node_id = node_id
        self._kapu = kapu
        self._ledger = ledger
        self._config = config or AgentConfig()
        self._compiler = TopologyCompiler()
        self._executor = DAGExecutor(
            kapu_registry=kapu,
            temporal_ledger=ledger,
            falkor_graph=falkor_graph,
        )
        self._active_dags: dict[str, DAGTopology] = {}
        self._neighbor_svs: dict[str, dict] = {}
        self._local_sv: dict = {}
        self._last_evolve: float = 0.0
        self._evolved_router: EvolutionResult | None = None
        self._route_weight_fn: Callable | None = None
        self._escalation = EscalationManager()

        # Graph-native agent anatomy (optional, but preferred).
        self._graph = falkor_graph
        self._graph_agent_id = graph_agent_id
        self._graph_runtime = GraphAgentRuntime(graph_agent_id) if graph_agent_id else None

        # Compile the seed routing weight function
        seed = source_to_genome(ROUTING_WEIGHT_SEED, "route_seed")
        self._route_weight_fn = seed.compile()

        log.info("agent_zero_init", node_id=node_id)

    # -- mesh callback (called by AhupuaaNode) ------------------------------

    def on_state_vector(self, sv: dict, source_id: str) -> None:
        """
        Process an inbound state-vector from the mesh.
        This is the main perception → decision → action loop.
        """
        self._neighbor_svs[source_id] = sv
        log.debug(
            "agent_sv_received",
            node=self.node_id,
            source=source_id,
            L=sv.get("L", "?"),
        )

        # Evaluate strain gradient across known topology
        self._evaluate_and_act()

    def set_local_state(self, sv: dict) -> None:
        """Update the agent's view of its own node's state."""
        self._local_sv = sv

    # -- core decision loop -------------------------------------------------

    def _evaluate_and_act(self) -> None:
        """
        The sense → decide → act cycle:
        1. Compute strain ranking across all known nodes
        2. Score candidates with evolved routing weight function
        3. If most-strained node exceeds threshold, compile a DAG
        4. Execute the DAG
        5. Log results
        """
        # Build full SV list for ranking
        all_svs = []
        if self._local_sv:
            all_svs.append(self._local_sv)
        for nid, nsv in self._neighbor_svs.items():
            all_svs.append(self._expand_compact_sv(nsv, nid))

        if not all_svs:
            return

        ranking = rank_by_strain(all_svs)
        if not ranking:
            return

        most_strained_id, worst_L = ranking[0]

        # Auto-resolve crises for nodes that have recovered
        for node_id, node_L in ranking:
            crisis_id = f"strain-{node_id}"
            if node_L >= 0.0 and crisis_id in self._escalation._active:
                self._escalation.resolve(crisis_id, witness_id=self.node_id)

        # Check if we're already handling too many crises
        self._cleanup_completed_dags()
        if len(self._active_dags) >= self._config.max_active_dags:
            log.warning(
                "agent_dag_limit",
                active=len(self._active_dags),
                limit=self._config.max_active_dags,
            )
            return

        # Only act if strain exceeds threshold
        if worst_L >= self._config.strain_threshold:
            return

        log.info(
            "agent_strain_detected",
            node=self.node_id,
            strained_node=most_strained_id,
            L=round(worst_L, 4),
            threshold=self._config.strain_threshold,
        )

        # Apply evolved routing weight to score the response
        route_score = self._score_route(most_strained_id)

        # Compile and execute a response DAG
        self._respond_to_strain(most_strained_id, worst_L)

        # Periodic evolution
        now = time.time()
        if now - self._last_evolve >= self._config.evolve_interval_sec:
            self._run_evolution(all_svs)
            self._last_evolve = now

    def _score_route(self, target_id: str) -> float:
        """Use the (possibly evolved) routing weight function to score a route."""
        target_sv = self._neighbor_svs.get(target_id, {})
        expanded = self._expand_compact_sv(target_sv, target_id)

        if self._route_weight_fn:
            try:
                score = self._route_weight_fn(expanded)
                if isinstance(score, (int, float)):
                    return float(score)
            except Exception:
                log.debug("route_weight_fn_error", exc_info=True)
        return 0.0

    def _respond_to_strain(self, strained_id: str, L: float) -> None:
        """Compile and execute a DAG to address the strained node."""

        # --- Graph-native execution path ---------------------------------
        # If a graph agent id is provided AND the graph is connected, then the
        # agent's plan is compiled from its *subgraph anatomy*.
        if self._graph_runtime and self._graph and self._graph.connected:
            loaded = self._graph_runtime.load(self._graph)
            if loaded:
                context = {
                    "source_id": self.node_id,
                    "target_id": strained_id,
                    # v4: default resource/quantity; can be refined to read
                    # inventories from Falkor.
                    "resource": "food",
                    "quantity": 1.0,
                }
                dag = self._graph_runtime.compile_plan(loaded.agent, self._compiler, context)
                dag.context.update({"current_sv": self._local_sv})
                self._active_dags[dag.dag_id] = dag
                self._executor.execute(dag)
                return

        # Evaluate escalation level
        crisis_id = f"strain-{strained_id}"
        esc = self._escalation.evaluate(
            crisis_id=crisis_id,
            crisis_node=strained_id,
            crisis_type="lagrangian_strain",
            current_L=L,
        )

        if L < -2.0:
            # Severe crisis — emergency response
            dag = self._compiler.compile_emergency_response(
                crisis_node_id=strained_id,
                crisis_type=f"severe_strain_L{esc.current_role.value}",
            )
        else:
            # Moderate strain — route resources
            dag = self._compiler.compile_resource_route(
                source_id=self.node_id,
                target_id=strained_id,
                resource="general",
                quantity=1.0,
            )

        # Inject current state and escalation context into DAG
        dag.context["current_sv"] = self._local_sv
        dag.context["escalation_level"] = esc.current_level
        dag.context["escalation_role"] = esc.current_role.value
        dag.context["kuleana_action"] = (
            "emergency_override" if esc.current_role == Role.ALII else None
        )

        # Execute
        self._active_dags[dag.dag_id] = dag
        result_dag = self._executor.execute(dag)

        # Log to ledger
        if self._ledger:
            self._ledger.append(LedgerEntry(
                entry_type="agent_action",
                source_node=self.node_id,
                target_node=strained_id,
                action=f"dag_executed:{result_dag.name}",
                lagrangian=L,
                payload={
                    "dag_id": result_dag.dag_id,
                    "complete": result_dag.is_complete,
                    "failures": result_dag.has_failures,
                    "task_count": len(result_dag.nodes),
                    "escalation_level": esc.current_level,
                    "escalation_role": esc.current_role.value,
                },
            ))

        log.info(
            "agent_dag_executed",
            dag_id=result_dag.dag_id,
            name=result_dag.name,
            complete=result_dag.is_complete,
        )

    # -- evolution ----------------------------------------------------------

    def _run_evolution(self, test_svs: list[dict]) -> None:
        """
        Run a generation of AST evolution on the routing weight function.
        Uses the current set of known state-vectors as test cases.
        The best genome's compiled function replaces the live router.
        """
        if not test_svs:
            return

        log.info("agent_evolution_start", test_cases=len(test_svs))

        seed = source_to_genome(
            ROUTING_WEIGHT_SEED,
            genome_id="route_seed",
        )

        engine = EvolutionEngine(
            population_size=12,
            generations=10,
            mutation_rate=0.05,
            kapu_registry=self._kapu,
        )

        result = engine.evolve(seed, test_svs)
        self._evolved_router = result

        # Hot-swap the live routing function
        if result.best_genome:
            new_fn = result.best_genome.compile()
            if new_fn is not None:
                self._route_weight_fn = new_fn
                log.info(
                    "agent_router_hot_swapped",
                    genome=result.best_genome.genome_id,
                    fitness=round(result.best_fitness, 4),
                )

        if self._ledger:
            self._ledger.append(LedgerEntry(
                entry_type="evolution",
                source_node=self.node_id,
                action="route_evolution_complete",
                payload={
                    "best_genome": result.best_genome.genome_id,
                    "best_fitness": round(result.best_fitness, 4),
                    "generations": result.generations_run,
                    "tested": result.population_tested,
                    "hot_swapped": new_fn is not None,
                },
            ))

        log.info(
            "agent_evolution_complete",
            best_genome=result.best_genome.genome_id,
            fitness=round(result.best_fitness, 4),
        )

    # -- helpers ------------------------------------------------------------

    def _expand_compact_sv(self, compact: dict, node_id: str) -> dict:
        """Expand a compact mesh SV into full Lagrangian-compatible format."""
        return {
            "node_id": node_id,
            "energy_w": float(compact.get("e", 0.0)),
            "energy_min_w": float(compact.get("em", 10.0)),
            "conn": float(compact.get("conn", 0)),
            "throughput": 0.0,
            "fulfillment": 0.0,
            "unmet": 0.0,
            "broken": 0.0,
            "latency": 0.0,
            "ts": float(compact.get("t", 0.0)),
        }

    def _cleanup_completed_dags(self) -> None:
        """Remove completed DAGs from the active set."""
        completed = [
            dag_id for dag_id, dag in self._active_dags.items()
            if dag.is_complete or dag.has_failures
        ]
        for dag_id in completed:
            del self._active_dags[dag_id]

    # -- public query API ---------------------------------------------------

    @property
    def active_dag_count(self) -> int:
        return len(self._active_dags)

    @property
    def escalation_manager(self) -> EscalationManager:
        return self._escalation

    @property
    def evolved_router(self) -> EvolutionResult | None:
        return self._evolved_router

    @property
    def route_weight_fn(self) -> Callable | None:
        return self._route_weight_fn

    def get_neighbor_count(self) -> int:
        return len(self._neighbor_svs)
