"""
Graph Zero — Resource Inventory Model

Each node maintains an in-memory inventory of physical resources.
Hana transactions debit/credit these inventories. The inventory
integrates with:
    - FalkorDB: Inventory state persisted as node properties
    - Temporal Ledger: Every inventory change is logged
    - Kapu: Harvest caps and energy floors are enforced
    - Lagrangian: Resource levels feed into the fitness function

Resource types are domain-specific to the Ahupua'a:
    - kalo (taro), ia (fish), wai (water), fuel, cargo
    - Solar energy (watts)
    - Generic supplies
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field

import structlog

log = structlog.get_logger("graph_zero.core.inventory")


@dataclass
class ResourceSlot:
    """A single resource type in a node's inventory."""
    resource: str
    quantity: float = 0.0
    capacity: float = float("inf")
    unit: str = "units"
    harvest_cap: float = float("inf")  # max harvestable per cycle
    last_updated: float = field(default_factory=time.time)

    @property
    def available_space(self) -> float:
        return max(0.0, self.capacity - self.quantity)

    @property
    def fill_pct(self) -> float:
        if self.capacity == float("inf"):
            return 0.0
        return (self.quantity / self.capacity) * 100.0 if self.capacity > 0 else 0.0


class Inventory:
    """
    Thread-safe resource inventory for a single node.

    Operations:
        - deposit(resource, qty): Add resources (from harvest or inbound transfer)
        - withdraw(resource, qty): Remove resources (for outbound transfer or consumption)
        - get(resource): Query current level
        - to_dict(): Snapshot for state-vector inclusion
    """

    def __init__(self, node_id: str, falkor_graph=None):
        self.node_id = node_id
        self._graph = falkor_graph
        self._slots: dict[str, ResourceSlot] = {}
        self._lock = threading.Lock()
        self._change_log: list[dict] = []
        # Best-effort load from FalkorDB (single source of truth)
        self._load_from_graph()

    def register(
        self,
        resource: str,
        initial_qty: float = 0.0,
        capacity: float = float("inf"),
        unit: str = "units",
        harvest_cap: float = float("inf"),
    ) -> None:
        """Register a new resource slot. Idempotent."""
        with self._lock:
            if resource not in self._slots:
                self._slots[resource] = ResourceSlot(
                    resource=resource,
                    quantity=initial_qty,
                    capacity=capacity,
                    unit=unit,
                    harvest_cap=harvest_cap,
                )
                log.info(
                    "resource_registered",
                    node=self.node_id,
                    resource=resource,
                    qty=initial_qty,
                    capacity=capacity,
                )
            self._persist_slots_to_graph()

    def deposit(self, resource: str, qty: float) -> float:
        """
        Add resources to inventory.
        Returns the actual amount deposited (may be less if at capacity).
        """
        if qty <= 0:
            return 0.0

        with self._lock:
            slot = self._slots.get(resource)
            if not slot:
                # Auto-register with unlimited capacity
                slot = ResourceSlot(resource=resource)
                self._slots[resource] = slot

            actual = min(qty, slot.available_space)
            slot.quantity += actual
            slot.last_updated = time.time()

            self._log_change("deposit", resource, actual)
            self._persist_slots_to_graph([resource])
            return actual

    def withdraw(self, resource: str, qty: float) -> float:
        """
        Remove resources from inventory.
        Returns the actual amount withdrawn (may be less if insufficient).
        """
        if qty <= 0:
            return 0.0

        with self._lock:
            slot = self._slots.get(resource)
            if not slot:
                return 0.0

            actual = min(qty, slot.quantity)
            slot.quantity -= actual
            slot.last_updated = time.time()

            self._log_change("withdraw", resource, actual)
            self._persist_slots_to_graph([resource])
            return actual

    def get(self, resource: str) -> float:
        """Get current quantity of a resource."""
        with self._lock:
            slot = self._slots.get(resource)
            return slot.quantity if slot else 0.0

    def get_slot(self, resource: str) -> ResourceSlot | None:
        """Get the full resource slot."""
        with self._lock:
            return self._slots.get(resource)

    def has_sufficient(self, resource: str, qty: float) -> bool:
        """Check if enough of a resource is available."""
        return self.get(resource) >= qty

    def get_harvest_cap(self, resource: str) -> float:
        """Get the harvest cap for a resource (for Kapu integration)."""
        with self._lock:
            slot = self._slots.get(resource)
            return slot.harvest_cap if slot else 0.0

    def to_dict(self) -> dict:
        """Snapshot of all resource levels for state-vector inclusion."""
        with self._lock:
            return {
                slot.resource: {
                    "qty": round(slot.quantity, 2),
                    "cap": slot.capacity if slot.capacity != float("inf") else -1,
                    "fill": round(slot.fill_pct, 1),
                    "unit": slot.unit,
                }
                for slot in self._slots.values()
            }

    def to_compact_dict(self) -> dict:
        """Minimal resource snapshot for mesh transmission."""
        with self._lock:
            return {
                slot.resource: round(slot.quantity, 1)
                for slot in self._slots.values()
                if slot.quantity > 0
            }

    @property
    def resource_names(self) -> list[str]:
        with self._lock:
            return list(self._slots.keys())

    @property
    def total_resources(self) -> float:
        with self._lock:
            return sum(s.quantity for s in self._slots.values())

    def _persist_slots_to_graph(self, resources: list[str] | None = None) -> None:
        """Persist selected (or all) resource slots to FalkorDB (best-effort)."""
        if not self._graph:
            return
        try:
            names = resources or list(self._slots.keys())
            for res in names:
                slot = self._slots.get(res)
                if not slot:
                    continue
                cap = slot.capacity if slot.capacity != float("inf") else -1.0
                harvest_cap = slot.harvest_cap if slot.harvest_cap != float("inf") else -1.0
                self._graph.upsert_resource_slot(
                    node_id=self.node_id,
                    resource=slot.resource,
                    qty=slot.quantity,
                    cap=cap,
                    unit=slot.unit,
                    harvest_cap=harvest_cap,
                )
        except Exception:
            log.warning("inventory_persist_failed", node=self.node_id, exc_info=True)

    def _load_from_graph(self) -> None:
        """Load inventory from FalkorDB HAS_RESOURCE edges."""
        if not self._graph:
            return
        try:
            rows = self._graph.get_inventory(self.node_id)
            if not rows:
                return
            for row in rows:
                res = row.get("resource")
                if not res:
                    continue
                if res not in self._slots:
                    self._slots[res] = ResourceSlot(resource=res)
                slot = self._slots[res]
                slot.quantity = float(row.get("qty") or 0.0)
                cap = row.get("cap")
                if cap is not None and float(cap) >= 0:
                    slot.capacity = float(cap)
                unit = row.get("unit")
                if unit:
                    slot.unit = str(unit)
                hcap = row.get("harvest_cap")
                if hcap is not None and float(hcap) >= 0:
                    slot.harvest_cap = float(hcap)
                slot.last_updated = float(row.get("updated_at") or slot.last_updated)
            log.info("inventory_loaded_from_falkor", node=self.node_id, resources=len(rows))
        except Exception:
            log.warning("inventory_load_failed", node=self.node_id, exc_info=True)

    def _log_change(self, action: str, resource: str, qty: float) -> None:
        self._change_log.append({
            "action": action,
            "resource": resource,
            "qty": qty,
            "ts": time.time(),
        })
        # Keep last 1000 changes in memory
        if len(self._change_log) > 1000:
            self._change_log = self._change_log[-500:]

    def get_change_log(self, limit: int = 50) -> list[dict]:
        """Get recent inventory changes."""
        with self._lock:
            return list(self._change_log[-limit:])


# ---------------------------------------------------------------------------
# Default resource configurations per node role
# ---------------------------------------------------------------------------

def create_garden_inventory(node_id: str, falkor_graph=None) -> Inventory:
    """Mauka upland farm — grows kalo, has water, solar."""
    inv = Inventory(node_id, falkor_graph=falkor_graph)
    inv.register("kalo", initial_qty=100.0, capacity=500.0, unit="kg", harvest_cap=50.0)
    inv.register("wai", initial_qty=200.0, capacity=1000.0, unit="liters")
    inv.register("solar_w", initial_qty=80.0, capacity=200.0, unit="watts")
    return inv


def create_harbor_inventory(node_id: str, falkor_graph=None) -> Inventory:
    """Makai coastal hub — stores fish, fuel, processes supplies."""
    inv = Inventory(node_id, falkor_graph=falkor_graph)
    inv.register("ia", initial_qty=50.0, capacity=300.0, unit="kg", harvest_cap=30.0)
    inv.register("fuel", initial_qty=100.0, capacity=500.0, unit="liters")
    inv.register("cargo", initial_qty=0.0, capacity=1000.0, unit="kg")
    inv.register("solar_w", initial_qty=40.0, capacity=100.0, unit="watts")
    return inv


def create_boat_inventory(node_id: str, falkor_graph=None) -> Inventory:
    """Mobile ocean node — catches fish, has fuel."""
    inv = Inventory(node_id, falkor_graph=falkor_graph)
    inv.register("ia", initial_qty=20.0, capacity=200.0, unit="kg", harvest_cap=40.0)
    inv.register("fuel", initial_qty=80.0, capacity=200.0, unit="liters")
    inv.register("wai", initial_qty=30.0, capacity=100.0, unit="liters")
    return inv


def create_truck_inventory(node_id: str, falkor_graph=None) -> Inventory:
    """Mobile land transport — carries cargo, has fuel."""
    inv = Inventory(node_id, falkor_graph=falkor_graph)
    inv.register("cargo", initial_qty=0.0, capacity=2000.0, unit="kg")
    inv.register("fuel", initial_qty=150.0, capacity=300.0, unit="liters")
    return inv


ROLE_INVENTORY_FACTORY = {
    "garden": create_garden_inventory,
    "harbor": create_harbor_inventory,
    "boat": create_boat_inventory,
    "truck": create_truck_inventory,
}


def create_inventory_for_role(node_id: str, role: str) -> Inventory:
    """Create a role-appropriate inventory."""
    factory = ROLE_INVENTORY_FACTORY.get(role, lambda nid: Inventory(nid))
    return factory(node_id)
