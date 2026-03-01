"""
Graph Zero — FalkorDB Schema & Connection Layer

Defines the core Cypher schema for the Ahupua'a node graph:
  - Static nodes: Garden, Harbor
  - Mobile nodes: Boat, Truck
  - Relationships: SUPPLIES, RECEIVES, IN_PROXIMITY (ephemeral)

All DB operations wrapped for resilience. If FalkorDB dies,
pending operations queue in memory and replay when it reconnects.
NO SQLITE. The memory queue is bounded; oldest entries drop if
the queue fills up (circuit-breaker pattern).
"""

import json
import threading
import time
from collections import deque
from dataclasses import dataclass

import structlog

log = structlog.get_logger("graph_zero.core.falkor_schema")

# ---------------------------------------------------------------------------
# Cypher schema definitions — executed once on bootstrap
# ---------------------------------------------------------------------------

SCHEMA_CONSTRAINTS = [
    "CREATE INDEX IF NOT EXISTS FOR (r:Resource) ON (r.name)",

    "CREATE INDEX IF NOT EXISTS FOR (g:Garden) ON (g.node_id)",
    "CREATE INDEX IF NOT EXISTS FOR (h:Harbor) ON (h.node_id)",
    "CREATE INDEX IF NOT EXISTS FOR (b:Boat)   ON (b.node_id)",
    "CREATE INDEX IF NOT EXISTS FOR (t:Truck)  ON (t.node_id)",
]


# Resource inventory is modeled in-graph (no JSON blobs):
# (n {node_id})-[:HAS_RESOURCE {qty,cap,unit,harvest_cap,updated_at}]->(:Resource {name})
RESOURCE_NODE_MERGE = """
MERGE (r:Resource {name: $resource})
RETURN r
"""

RESOURCE_EDGE_UPSERT = """
MATCH (n {node_id: $node_id})
MERGE (r:Resource {name: $resource})
MERGE (n)-[e:HAS_RESOURCE]->(r)
SET e.qty = $qty,
    e.cap = $cap,
    e.unit = $unit,
    e.harvest_cap = $harvest_cap,
    e.updated_at = $updated_at
RETURN e
"""

RESOURCE_EDGE_ADJUST = """
MATCH (n {node_id: $node_id})
MERGE (r:Resource {name: $resource})
MERGE (n)-[e:HAS_RESOURCE]->(r)
SET e.qty = coalesce(e.qty, 0.0) + $delta,
    e.updated_at = $updated_at
RETURN e.qty AS qty
"""

QUERY_NODE_INVENTORY = """
MATCH (n {node_id: $node_id})-[e:HAS_RESOURCE]->(r:Resource)
RETURN r.name AS resource, e.qty AS qty, e.cap AS cap, e.unit AS unit, e.harvest_cap AS harvest_cap, e.updated_at AS updated_at
"""

SCHEMA_SEED_TEMPLATE = """
MERGE (n:{label} {{node_id: $node_id}})
SET n.name       = $name,
    n.lat        = $lat,
    n.lon        = $lon,
    n.role_tensor = $role_tensor,
    n.energy_w   = $energy_w,
    n.updated_at = $updated_at
RETURN n
"""

PROXIMITY_EDGE_UPSERT = """
MATCH (a {{node_id: $src_id}}), (b {{node_id: $dst_id}})
MERGE (a)-[r:IN_PROXIMITY]->(b)
SET r.rssi       = $rssi,
    r.created_at = $created_at
RETURN r
"""

PROXIMITY_EDGE_PRUNE = """
MATCH ()-[r:IN_PROXIMITY]->()
WHERE r.created_at < $cutoff
DELETE r
"""

SUPPLY_EDGE_UPSERT = """
MATCH (a {{node_id: $src_id}}), (b {{node_id: $dst_id}})
MERGE (a)-[r:SUPPLIES {{resource: $resource}}]->(b)
SET r.qty        = $qty,
    r.hana_cost  = $hana_cost,
    r.updated_at = $updated_at
RETURN r
"""

# Live graph queries for the topology compiler

# Fetch a single node snapshot (including inventory blob)
QUERY_NODE_BY_ID = """
MATCH (n {node_id: $node_id})
RETURN labels(n)[0] AS label,
       n.node_id AS node_id,
       n.name AS name,
       n.lat AS lat,
       n.lon AS lon,
       n.role_tensor AS role_tensor,
       n.energy_w AS energy_w,
       n.updated_at AS updated_at
"""

# Persist inventory blob on a node (JSON string)

QUERY_ALL_NODES = """
MATCH (n) WHERE n.node_id IS NOT NULL
RETURN n.node_id AS node_id, n.name AS name, n.energy_w AS energy_w,
       n.role_tensor AS role, n.lat AS lat, n.lon AS lon,
       n.updated_at AS updated_at, labels(n) AS labels
"""

QUERY_NODE_NEIGHBORS = """
MATCH (a {{node_id: $node_id}})-[r:IN_PROXIMITY]-(b)
RETURN b.node_id AS neighbor_id, b.name AS name,
       b.energy_w AS energy_w, r.rssi AS rssi,
       r.created_at AS edge_created
"""

QUERY_SUPPLY_CHAINS = """
MATCH (a)-[r:SUPPLIES]->(b)
RETURN a.node_id AS source, b.node_id AS target,
       r.resource AS resource, r.qty AS qty,
       r.hana_cost AS hana_cost
"""


# ---------------------------------------------------------------------------
# In-memory spill queue — the "never die" buffer (no SQLite)
# ---------------------------------------------------------------------------

@dataclass
class PendingOp:
    cypher: str
    params: dict
    queued_at: float


class SpillQueue:
    """
    Thread-safe bounded in-memory queue for failed Cypher operations.
    When FalkorDB reconnects, operations are replayed in order.
    If the queue fills, oldest entries are dropped (circuit breaker).
    """

    def __init__(self, max_size: int = 10000):
        self._queue: deque[PendingOp] = deque(maxlen=max_size)
        self._lock = threading.Lock()

    def push(self, cypher: str, params: dict) -> None:
        with self._lock:
            self._queue.append(PendingOp(cypher=cypher, params=params, queued_at=time.time()))
        log.warning("spill_queued", cypher=cypher[:80], queue_size=len(self._queue))

    def pop_batch(self, batch_size: int = 50) -> list[PendingOp]:
        with self._lock:
            batch = []
            for _ in range(min(batch_size, len(self._queue))):
                batch.append(self._queue.popleft())
            return batch

    def requeue(self, ops: list[PendingOp]) -> None:
        """Put failed ops back at the front of the queue."""
        with self._lock:
            for op in reversed(ops):
                self._queue.appendleft(op)

    @property
    def size(self) -> int:
        return len(self._queue)

    @property
    def empty(self) -> bool:
        return len(self._queue) == 0


# ---------------------------------------------------------------------------
# FalkorDB connection wrapper
# ---------------------------------------------------------------------------

class FalkorGraph:
    """
    Thin resilient wrapper around FalkorDB (redis-graph protocol).

    On connection or query failure the operation is spilled to an
    in-memory queue and retried on the next drain cycle.
    Zero SQLite. Zero disk I/O for the spill path.
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 6379,
        graph_name: str = "ahupuaa",
        spill_max_size: int = 10000,
    ):
        self._host = host
        self._port = port
        self._graph_name = graph_name
        self._graph = None
        self._spill = SpillQueue(max_size=spill_max_size)
        self._connect()

    # -- connection lifecycle -----------------------------------------------

    def _connect(self) -> None:
        try:
            from falkordb import FalkorDB as FalkorDBClient

            client = FalkorDBClient(host=self._host, port=self._port)
            self._graph = client.select_graph(self._graph_name)
            log.info(
                "falkor_connected",
                host=self._host,
                port=self._port,
                graph=self._graph_name,
            )
        except Exception:
            self._graph = None
            log.error("falkor_connect_failed", exc_info=True)

    @property
    def connected(self) -> bool:
        return self._graph is not None

    # -- query execution with spill-on-failure ------------------------------

    def query(self, cypher: str, params: dict | None = None, *, _unsafe_write: bool = False) -> object | None:
        """Execute a Cypher query.

        Reads are allowed directly.

        Writes MUST flow through apply_mutation(), which enforces the One Gate.
        This method will reject obvious write statements unless _unsafe_write
        is explicitly set (used only for controlled internal plumbing).

        On DB failure, the operation is spilled to the in-memory queue.
        """

        params = params or {}

        # Guard against bypassing the One Gate.
        if not _unsafe_write:
            up = cypher.upper()
            if any(tok in up for tok in (" CREATE ", " MERGE ", " SET ", " DELETE ", " REMOVE ")):
                log.error("unsafe_write_rejected", cypher=cypher[:120])
                raise RuntimeError("Graph write rejected: use apply_mutation()")

        if not self.connected:
            log.warning("falkor_offline_spill", cypher=cypher[:80])
            self._spill.push(cypher, params)
            return None

        try:
            result = self._graph.query(cypher, params)
            log.debug("falkor_query_ok", cypher=cypher[:80])
            return result
        except Exception:
            log.error("falkor_query_failed", cypher=cypher[:80], exc_info=True)
            self._spill.push(cypher, params)
            self._graph = None  # mark disconnected; next call will retry
            return None

    # -- validity-gated writes --------------------------------------------

    def apply_mutation(
        self,
        mutation,
        certificate=None,
    ) -> object | None:
        """Apply a world-changing mutation through the One Gate.

        This enforces that *all* graph writes that matter flow through a
        single validity predicate. The predicate runs even when FalkorDB is
        offline; in that case, the write is spilled only if authorized.

        Parameters
        ----------
        mutation: core.validity.Mutation
        certificate: core.validity.Certificate | None
        """

        from core.validity import validate_mutation

        ok, reason, req = validate_mutation(mutation, certificate)
        if not ok:
            log.warning(
                "mutation_rejected",
                reason=reason,
                required=req.value,
                desc=getattr(mutation, "description", ""),
            )
            return None

        # If we're offline, spill the authorized mutation and return a
        # non-None sentinel so callers can distinguish "authorized but
        # deferred" from "rejected".
        if not self.connected:
            self._spill.push(mutation.cypher, mutation.params)
            return {"spilled": True, "required": req.value, "reason": reason}

        return self.query(mutation.cypher, mutation.params, _unsafe_write=True)


    # -- schema bootstrap ---------------------------------------------------

    def bootstrap_schema(self) -> None:
        """Create indexes and constraints. Safe to call repeatedly."""
        from core.validity import Mutation, Provenance, ProvenanceType

        prov = Provenance(ProvenanceType.SYSTEM, by="schema_bootstrap")
        for stmt in SCHEMA_CONSTRAINTS:
            m = Mutation(
                description="bootstrap_schema",
                cypher=stmt,
                params={},
                provenance=prov,
            )
            self.apply_mutation(m, certificate=None)
        log.info("falkor_schema_bootstrapped")

    # -- node CRUD ----------------------------------------------------------

    def upsert_node(
        self,
        label: str,
        node_id: str,
        name: str,
        lat: float,
        lon: float,
        role_tensor: str,
        energy_w: float,
    ) -> object | None:
        cypher = SCHEMA_SEED_TEMPLATE.format(label=label)
        params = {
            "node_id": node_id,
            "name": name,
            "lat": lat,
            "lon": lon,
            "role_tensor": role_tensor,
            "energy_w": energy_w,
            "updated_at": time.time(),
        }
        from core.validity import Mutation, Provenance, ProvenanceType

        m = Mutation(
            description=f"upsert_node:{label}:{node_id}",
            cypher=cypher,
            params=params,
            provenance=Provenance(ProvenanceType.INFERENCE, by=f"node::{node_id}"),
        )
        return self.apply_mutation(m, certificate=None)

    # -- ephemeral proximity edges ------------------------------------------

    def upsert_proximity(self, src_id: str, dst_id: str, rssi: float) -> object | None:
        from core.validity import Mutation, Provenance, ProvenanceType

        m = Mutation(
            description=f"upsert_proximity:{src_id}->{dst_id}",
            cypher=PROXIMITY_EDGE_UPSERT,
            params={"src_id": src_id, "dst_id": dst_id, "rssi": rssi, "created_at": time.time()},
            provenance=Provenance(ProvenanceType.INFERENCE, by=f"node::{src_id}"),
        )
        return self.apply_mutation(m, certificate=None)

    def prune_stale_proximity(self, max_age_sec: float = 300.0) -> object | None:
        cutoff = time.time() - max_age_sec
        from core.validity import Mutation, Provenance, ProvenanceType

        m = Mutation(
            description="prune_stale_proximity",
            cypher=PROXIMITY_EDGE_PRUNE,
            params={"cutoff": cutoff},
            provenance=Provenance(ProvenanceType.INFERENCE, by="node_runtime"),
        )
        return self.apply_mutation(m, certificate=None)

    # -- supply edges -------------------------------------------------------

    def upsert_supply(
        self, src_id: str, dst_id: str, resource: str, qty: float, hana_cost: float,
    ) -> object | None:
        from core.validity import Mutation, Provenance, ProvenanceType

        m = Mutation(
            description=f"upsert_supply:{src_id}->{dst_id}:{resource}",
            cypher=SUPPLY_EDGE_UPSERT,
            params={
                "src_id": src_id,
                "dst_id": dst_id,
                "resource": resource,
                "qty": qty,
                "hana_cost": hana_cost,
                "updated_at": time.time(),
            },
            provenance=Provenance(ProvenanceType.INFERENCE, by=f"node::{src_id}"),
        )
        return self.apply_mutation(m, certificate=None)

    # -- live graph queries -------------------------------------------------

    def get_all_nodes(self) -> list[dict]:
        """Query all nodes for the topology compiler."""
        result = self.query(QUERY_ALL_NODES)
        if not result:
            return []
        try:
            return [dict(zip([h[1] for h in result.header], row)) for row in result.result_set]
        except Exception:
            log.error("get_all_nodes_parse_failed", exc_info=True)
            return []

    def get_neighbors(self, node_id: str) -> list[dict]:
        """Get all proximity neighbors for a node."""
        result = self.query(QUERY_NODE_NEIGHBORS, {"node_id": node_id})
        if not result:
            return []
        try:
            return [dict(zip([h[1] for h in result.header], row)) for row in result.result_set]
        except Exception:
            return []

    def get_supply_chains(self) -> list[dict]:
        """Get all supply relationships."""
        result = self.query(QUERY_SUPPLY_CHAINS)
        if not result:
            return []
        try:
            return [dict(zip([h[1] for h in result.header], row)) for row in result.result_set]
        except Exception:
            return []
    def get_node(self, node_id: str) -> dict | None:
        """Fetch a single node snapshot by node_id."""
        result = self.query(QUERY_NODE_BY_ID, {"node_id": node_id})
        if not result:
            return None
        try:
            headers = [h[1] for h in result.header]
            row = result.result_set[0] if result.result_set else None
            return dict(zip(headers, row)) if row else None
        except Exception:
            log.error("get_node_parse_failed", exc_info=True)
            return None

    # -- inventory (graph-native, atomic increments) ------------------------

    def upsert_resource_slot(
        self,
        node_id: str,
        resource: str,
        qty: float,
        cap: float,
        unit: str,
        harvest_cap: float,
    ) -> object | None:
        """Idempotently create/update a resource slot edge."""
        from core.validity import Mutation, Provenance, ProvenanceType

        m = Mutation(
            description=f"upsert_resource_slot:{node_id}:{resource}",
            cypher=RESOURCE_EDGE_UPSERT,
            params={
                "node_id": node_id,
                "resource": resource,
                "qty": float(qty),
                "cap": float(cap),
                "unit": unit,
                "harvest_cap": float(harvest_cap),
                "updated_at": time.time(),
            },
            provenance=Provenance(ProvenanceType.INFERENCE, by=f"node::{node_id}"),
        )
        return self.apply_mutation(m, certificate=None)

    def adjust_resource_qty(self, node_id: str, resource: str, delta: float) -> float | None:
        """Atomically adjust resource qty by delta and return new qty."""
        from core.validity import Mutation, Provenance, ProvenanceType

        m = Mutation(
            description=f"adjust_resource_qty:{node_id}:{resource}:{delta}",
            cypher=RESOURCE_EDGE_ADJUST,
            params={"node_id": node_id, "resource": resource, "delta": float(delta), "updated_at": time.time()},
            provenance=Provenance(ProvenanceType.INFERENCE, by=f"node::{node_id}"),
        )
        result = self.apply_mutation(m, certificate=None)
        if not result or not getattr(result, "result_set", None):
            return None
        try:
            return float(result.result_set[0][0])
        except Exception:
            return None

    def get_inventory(self, node_id: str) -> list[dict]:
        """Return inventory rows for a node."""
        result = self.query(QUERY_NODE_INVENTORY, {"node_id": node_id})
        if not result:
            return []
        try:
            headers = [h[1] for h in result.header]
            return [dict(zip(headers, row)) for row in result.result_set]
        except Exception:
            return []



    # -- spill queue drain --------------------------------------------------

    def drain_spill_queue(self, batch_size: int = 50) -> int:
        """Replay spilled operations back into FalkorDB."""
        if self._spill.empty:
            return 0

        if not self.connected:
            self._connect()
        if not self.connected:
            return 0

        batch = self._spill.pop_batch(batch_size)
        replayed = 0
        failed = []

        for op in batch:
            try:
                # Replaying a spilled op is safe because it was already
                # validated when originally accepted/spilled. We still route
                # through the wrapper so write-token detection doesn't block.
                self.query(op.cypher, op.params, _unsafe_write=True)
                replayed += 1
            except Exception:
                log.warning("spill_drain_replay_failed", exc_info=True)
                failed.append(op)
                failed.extend(batch[batch.index(op) + 1:] if op in batch else [])
                break

        if failed:
            self._spill.requeue(failed)

        if replayed:
            log.info("spill_drain_complete", replayed=replayed, pending=self._spill.size)
        return replayed

    @property
    def spill_queue_size(self) -> int:
        return self._spill.size
