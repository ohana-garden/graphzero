"""
Graph Zero — Ahupua'a Node State Machine

The central orchestrator for a single node.  It wires together:
    - FalkorDB graph (spatial/state)
    - Temporal ledger (Graphiti + in-memory buffer)
    - Mesh transport (Reticulum/LXMF)
    - Lagrangian fitness engine
    - Kapu boundary checks
    - Kuleana witness verification

Lifecycle:
    1. boot()      — connect DBs, bootstrap schema, start mesh listener
    2. run()       — enter main event loop (heartbeat + spill drain)
    3. shutdown()  — graceful teardown
"""

from __future__ import annotations

import threading
import time

import structlog

from config.settings import InterfaceMode, Settings, load_settings
from core.falkor_schema import FalkorGraph
from core.inventory import (
    Inventory,
    create_boat_inventory,
    create_garden_inventory,
    create_harbor_inventory,
    create_truck_inventory,
)
from core.hana import HanaLedger
from core.kapu import KapuRegistry, seed_kapu_to_graph
from core.agent_schema import cypher_seed_default_agent
from core.vm_schema import seed_task_kinds
from core.validity_policy import seed_validity_policy, load_validity_policy
from core.validity import set_validity_policy
from core.lagrangian import lagrangian, rank_by_strain
from core.temporal_ledger import LedgerEntry, TemporalLedger

log = structlog.get_logger("graph_zero.core.state_machine")


class NodeState:
    """Mutable local state held in memory between mesh cycles."""

    def __init__(self, settings: Settings):
        self.node_id = settings.node.node_id
        self.node_name = settings.node.node_name
        self.role = settings.node.node_role
        self.lat = settings.node.lat
        self.lon = settings.node.lon
        self.energy_w: float = 0.0
        self.energy_min_w: float = 10.0
        self.neighbors: dict[str, dict] = {}   # node_id → last state-vector
        self.inventory: Inventory | None = None
        self.lagrangian_L: float = 0.0
        self.last_heartbeat: float = 0.0

    def to_state_vector(self) -> dict:
        """Compress local state into a mesh-transmittable dict."""
        return {
            "n": self.node_id,
            "r": self.role.value,
            "la": self.lat,
            "lo": self.lon,
            "e": self.energy_w,
            "em": self.energy_min_w,
            "L": round(self.lagrangian_L, 4),
            "conn": len(self.neighbors),
            "inv": self.inventory.to_compact_dict() if self.inventory else {},
            "t": time.time(),
        }

    def full_state_vector(self) -> dict:
        """Full state-vector with all fields for Lagrangian computation."""
        return {
            "node_id": self.node_id,
            "energy_w": self.energy_w,
            "energy_min_w": self.energy_min_w,
            "conn": len(self.neighbors),
            "throughput": 0.0,
            "fulfillment": 0.0,
            "unmet": 0.0,
            "broken": 0.0,
            "inventory_total": self.inventory.total_resources if self.inventory else 0.0,
            "latency": 0.0,
            "lagrangian": self.lagrangian_L,
            "ts": time.time(),
        }


class AhupuaaNode:
    """
    The main state machine for a single Ahupua'a node.
    """

    def __init__(self, settings: Settings | None = None):
        self._settings = settings or load_settings()
        self._state = NodeState(self._settings)
        self._graph: FalkorGraph | None = None
        self._ledger: TemporalLedger | None = None
        self._hana: HanaLedger | None = None
        self._kapu = KapuRegistry()
        self._mesh = None   # set in boot() if RNS available
        self._running = False
        self._thread: threading.Thread | None = None
        self._agent = None  # set externally by agent layer

    # -- lifecycle ----------------------------------------------------------

    def boot(self) -> None:
        """Initialize all subsystems."""
        log.info("node_booting", node_id=self._state.node_id)

        # 1. FalkorDB spatial graph — in-memory SpillQueue for resilience
        self._graph = FalkorGraph(
            host=self._settings.falkor.host,
            port=self._settings.falkor.port,
            graph_name=self._settings.falkor.graph_name,
            spill_max_size=self._settings.falkor.spill_max_size,
        )
        self._graph.bootstrap_schema()

        # Seed and load validity policy from graph (policy-as-data)
        seed_validity_policy(self._graph)
        protected, class_map = load_validity_policy(self._graph)
        set_validity_policy(set(protected), class_map)

        # Seed graph-native task semantics (TaskKinds + Op programs)
        seed_task_kinds(self._graph)

        # Seed this node into the graph
        self._graph.upsert_node(
            label=self._state.role.value.capitalize(),
            node_id=self._state.node_id,
            name=self._state.node_name,
            lat=self._state.lat,
            lon=self._state.lon,
            role_tensor=self._state.role.value,
            energy_w=self._state.energy_w,
        )


        # Inventory (single source of truth = FalkorDB)
        # Runtime holds a cache; authoritative snapshot is stored as node.inventory.
        role = self._state.role.value
        if role == "garden":
            self._state.inventory = create_garden_inventory(self._state.node_id, falkor_graph=self._graph)
        elif role == "harbor":
            self._state.inventory = create_harbor_inventory(self._state.node_id, falkor_graph=self._graph)
        elif role == "boat":
            self._state.inventory = create_boat_inventory(self._state.node_id, falkor_graph=self._graph)
        elif role == "truck":
            self._state.inventory = create_truck_inventory(self._state.node_id, falkor_graph=self._graph)
        else:
            self._state.inventory = Inventory(self._state.node_id, falkor_graph=self._graph)

        # Seed Kapu root nodes
        seed_kapu_to_graph(self._graph, self._kapu)

        # Seed the default graph-native agent definition (idempotent).
        # This makes the agent *a subgraph* rather than a Python-only object.
        agent_id = f"agent::{self._state.node_id}"
        for cypher, params in cypher_seed_default_agent(
            agent_id=agent_id,
            name=f"Agent for {self._state.node_name}",
            role=self._state.role.value,
        ):
            from core.validity import Mutation, Provenance, ProvenanceType

            m = Mutation(
                description="bootstrap_seed_default_agent",
                cypher=cypher,
                params=params,
                provenance=Provenance(ProvenanceType.SYSTEM, by=self._state.node_id),
                declared_labels_touched=("Agent", "Capability", "Constraint", "Objective", "PlanTemplate", "TaskTemplate"),
            )
            self._graph.apply_mutation(m, certificate=None)

        # 2. Temporal ledger — Graphiti on FalkorDB + in-memory buffer
        self._ledger = TemporalLedger(
            falkor_host=self._settings.falkor.host,
            falkor_port=self._settings.falkor.port,
            group_id=self._settings.falkor.graphiti_group_id,
        )
        self._ledger.append(LedgerEntry(
            entry_type="state_change",
            source_node=self._state.node_id,
            action="node_boot",
            payload={"role": self._state.role.value},
        ))

        # 2b. Hana transaction ledger — wired to both temporal ledger and FalkorDB
        self._hana = HanaLedger(
            temporal_ledger=self._ledger,
            falkor_graph=self._graph,
            kapu_registry=self._kapu,
        )
        # Register this node's inventory for debit/credit on Hana execute
        if self._state.inventory:
            self._hana.register_inventory(self._state.node_id, self._state.inventory)

        # 3. Mesh transport (optional)
        # Even if RNS/LXMF are installed, we only initialize the mesh when
        # explicitly enabled. This avoids side-effects (and potential hangs)
        # in test/CI or offline environments.
        if not getattr(self._settings.mesh, "enabled", False):
            log.info("mesh_disabled", node_id=self._state.node_id)
            self._mesh = None
        else:
            try:
                from core.npu_compress import CompressionPipeline
                from transport.reticulum_mesh import MeshNode, InterfaceMode as MeshInterfaceMode

                # NPU compression pipeline for <100 byte payloads
                npu_pipeline = CompressionPipeline(
                    use_delta=True,
                    delta_threshold=0.05,
                    max_payload_bytes=100,
                )

                # Map config InterfaceMode to transport InterfaceMode
                mode_map = {
                    InterfaceMode.TCP_SERVER: MeshInterfaceMode.TCP_SERVER,
                    InterfaceMode.TCP_CLIENT: MeshInterfaceMode.TCP_CLIENT,
                    InterfaceMode.LORA: MeshInterfaceMode.LORA,
                }
                mesh_mode = mode_map.get(
                    self._settings.mesh.interface_mode,
                    MeshInterfaceMode.TCP_CLIENT,
                )

                overrides = {}
                if mesh_mode == MeshInterfaceMode.TCP_CLIENT:
                    overrides["target_host"] = self._settings.mesh.tcp_host
                    overrides["target_port"] = self._settings.mesh.tcp_port
                elif mesh_mode == MeshInterfaceMode.TCP_SERVER:
                    overrides["listen_ip"] = self._settings.mesh.tcp_host
                    overrides["listen_port"] = self._settings.mesh.tcp_port
                elif mesh_mode == MeshInterfaceMode.LORA:
                    overrides["port"] = self._settings.mesh.lora_device
                    overrides["frequency"] = self._settings.mesh.lora_freq
                    overrides["bandwidth"] = self._settings.mesh.lora_bw
                    overrides["spreadingfactor"] = self._settings.mesh.lora_sf
                    overrides["txpower"] = self._settings.mesh.lora_txpower

                self._mesh = MeshNode(
                    node_name=self._state.node_id,
                    on_delivery=self._on_mesh_delivery,
                    interface_mode=mesh_mode,
                    config_dir=self._settings.mesh.config_dir,
                    announce_interval=self._settings.mesh.announce_interval,
                    compression_pipeline=npu_pipeline,
                    **overrides,
                )
                self._mesh.start()
            except ImportError:
                log.warning("mesh_rns_not_installed")
                self._mesh = None
            except Exception:
                log.warning("mesh_unavailable", exc_info=True)
                self._mesh = None

        log.info(
            "node_booted",
            node_id=self._state.node_id,
            graph_connected=self._graph.connected if self._graph else False,
            ledger_connected=self._ledger.connected if self._ledger else False,
            mesh_running=self._mesh is not None,
        )

    def run(self) -> None:
        """Start the main heartbeat/drain loop in a background thread."""
        self._running = True
        self._thread = threading.Thread(
            target=self._main_loop,
            name=f"node-{self._state.node_id}",
            daemon=True,
        )
        self._thread.start()
        log.info("node_running", node_id=self._state.node_id)

    def shutdown(self) -> None:
        """Graceful shutdown."""
        log.info("node_shutting_down", node_id=self._state.node_id)
        self._running = False

        if self._mesh:
            try:
                self._mesh.stop()
            except Exception:
                log.error("mesh_stop_error", exc_info=True)

        if self._ledger:
            self._ledger.append(LedgerEntry(
                entry_type="state_change",
                source_node=self._state.node_id,
                action="node_shutdown",
            ))
            self._ledger.close()

        if self._thread:
            self._thread.join(timeout=10)

        log.info("node_shutdown_complete", node_id=self._state.node_id)

    # -- main loop ----------------------------------------------------------

    def _main_loop(self) -> None:
        cfg = self._settings.physics
        drain_interval = cfg.spill_drain_interval_sec
        heartbeat_interval = cfg.heartbeat_interval_sec
        prune_ttl = cfg.proximity_ttl_sec
        ledger_drain_interval = cfg.ledger_drain_interval_sec

        last_drain = 0.0
        last_heartbeat = 0.0
        last_prune = 0.0
        last_ledger_drain = 0.0

        while self._running:
            now = time.time()

            # Heartbeat: recompute local Lagrangian, broadcast state
            if now - last_heartbeat >= heartbeat_interval:
                self._heartbeat()
                last_heartbeat = now

            # Drain FalkorDB spill queue (in-memory)
            if now - last_drain >= drain_interval:
                if self._graph:
                    self._graph.drain_spill_queue(cfg.spill_drain_batch)
                last_drain = now

            # Drain temporal ledger to Graphiti
            if now - last_ledger_drain >= ledger_drain_interval:
                if self._ledger:
                    self._ledger.drain_to_graphiti(cfg.ledger_drain_batch)
                last_ledger_drain = now

            # Prune stale proximity edges + expire stale Hana transactions
            if now - last_prune >= prune_ttl:
                if self._graph:
                    self._graph.prune_stale_proximity(prune_ttl)
                if self._hana:
                    self._hana.expire_stale(max_age_sec=prune_ttl)
                last_prune = now

            time.sleep(1)  # 1Hz tick

    def _heartbeat(self) -> None:
        """Recompute Lagrangian, update graph, broadcast state."""
        sv = self._state.full_state_vector()
        self._state.lagrangian_L = lagrangian(
            sv,
            self._settings.physics.kinetic_weight,
            self._settings.physics.strain_weight,
        )
        self._state.last_heartbeat = time.time()

        # Update self in graph
        if self._graph:
            self._graph.upsert_node(
                label=self._state.role.value.capitalize(),
                node_id=self._state.node_id,
                name=self._state.node_name,
                lat=self._state.lat,
                lon=self._state.lon,
                role_tensor=self._state.role.value,
                energy_w=self._state.energy_w,
            )

        # Broadcast compact state-vector over mesh
        if self._mesh:
            compact = self._state.to_state_vector()
            self._mesh.broadcast_state_vector(compact)

        log.debug(
            "heartbeat",
            node=self._state.node_id,
            L=round(self._state.lagrangian_L, 4),
            neighbors=len(self._state.neighbors),
        )

    # -- mesh delivery callback ---------------------------------------------

    def _on_mesh_delivery(self, sv: dict, source_hash: bytes) -> None:
        """
        Called by the mesh transport when a state-vector arrives.
        Validates, stores, and forwards to agent layer.
        """
        source_id = sv.get("n", "unknown")
        log.info(
            "mesh_delivery",
            local=self._state.node_id,
            remote=source_id,
        )

        # Store neighbor state
        sv["lxmf_hash"] = source_hash.hex() if source_hash else ""
        self._state.neighbors[source_id] = sv

        # Upsert proximity edge in graph
        if self._graph:
            self._graph.upsert_proximity(
                self._state.node_id,
                source_id,
                rssi=float(sv.get("rssi", -80.0)),
            )

        # Log to temporal ledger
        if self._ledger:
            self._ledger.append(LedgerEntry(
                entry_type="state_change",
                source_node=source_id,
                target_node=self._state.node_id,
                action="proximity_update",
                lagrangian=float(sv.get("L", 0.0)),
                payload={"energy": sv.get("e", 0), "conn": sv.get("conn", 0)},
            ))

        # Forward to agent for decision-making
        if self._agent:
            try:
                self._agent.on_state_vector(sv, source_id)
            except Exception:
                log.error("agent_callback_error", exc_info=True)

    # -- public API for agent layer -----------------------------------------

    @property
    def state(self) -> NodeState:
        return self._state

    @property
    def graph(self) -> FalkorGraph | None:
        return self._graph

    @property
    def ledger(self) -> TemporalLedger | None:
        return self._ledger

    @property
    def kapu(self) -> KapuRegistry:
        return self._kapu

    @property
    def hana(self) -> HanaLedger | None:
        return self._hana

    def set_agent(self, agent) -> None:
        self._agent = agent

    def get_strain_ranking(self) -> list[tuple[str, float]]:
        """Rank all known nodes by Lagrangian strain."""
        all_svs = [self._state.full_state_vector()]
        for nsv in self._state.neighbors.values():
            all_svs.append({
                "node_id": nsv.get("n", "unknown"),
                "energy_w": float(nsv.get("e", 0.0)),
                "energy_min_w": float(nsv.get("em", 10.0)),
                "conn": float(nsv.get("conn", 0)),
                "throughput": 0.0,
                "fulfillment": 0.0,
                "unmet": 0.0,
                "broken": 0.0,
                "inventory_total": 0.0,  # unknown for remote nodes
                "latency": 0.0,
                "ts": float(nsv.get("t", 0.0)),
            })
        return rank_by_strain(
            all_svs,
            self._settings.physics.kinetic_weight,
            self._settings.physics.strain_weight,
        )# 0. Seed graph-native task semantics (TaskKinds + Op programs)
        seed_task_kinds(self._graph)

        
