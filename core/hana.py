"""
Graph Zero — Hana Thermodynamic Transaction Model

"Hana" (Hawaiian: work, energy) is the unit of account for the
Ahupua'a economy.  Every resource transfer, harvest, or action
has a Hana cost computed from the Lagrangian gradient.

The Hana model ensures:
    1. Conservation: total Hana in the system is bounded
    2. Thermodynamic pricing: actions that increase systemic strain
       cost more Hana; actions that relieve strain are cheaper
    3. Gradient-driven allocation: resources flow from abundance
       to scarcity along the Lagrangian gradient

Transaction lifecycle:
    1. Agent proposes a transfer (source → target, resource, qty)
    2. Hana cost is computed from Lagrangian delta
    3. Kapu boundaries are checked
    4. If approved + witnessed, the transaction executes
    5. Entry is appended to the temporal ledger
    6. FalkorDB supply edges are updated
"""

from __future__ import annotations

import math
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum

import structlog

from core.lagrangian import lagrangian

log = structlog.get_logger("graph_zero.core.hana")


class TransactionType(Enum):
    TRANSFER = "transfer"       # resource from A → B
    HARVEST = "harvest"         # extraction from environment
    TRANSFORM = "transform"     # processing (e.g. kalo → poi)
    STORE = "store"             # deposit into reserve
    CONSUME = "consume"         # consumption (leaves the system)


class TransactionStatus(Enum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    WITNESSED = "witnessed"
    EXECUTED = "executed"
    REJECTED = "rejected"
    EXPIRED = "expired"


@dataclass
class HanaTransaction:
    """A single thermodynamic transaction in the Ahupua'a."""
    tx_id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    tx_type: TransactionType = TransactionType.TRANSFER
    source_node: str = ""
    target_node: str = ""
    resource: str = ""
    quantity: float = 0.0
    hana_cost: float = 0.0
    lagrangian_before: float = 0.0
    lagrangian_after: float = 0.0
    status: TransactionStatus = TransactionStatus.PROPOSED
    proposed_at: float = field(default_factory=time.time)
    executed_at: float = 0.0
    witness_id: str = ""
    metadata: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Hana cost computation — thermodynamic pricing
# ---------------------------------------------------------------------------

def compute_hana_cost(
    source_sv: dict,
    target_sv: dict,
    quantity: float,
    base_rate: float = 1.0,
) -> float:
    """
    Compute the Hana cost of a transfer from source to target.

    The cost is proportional to:
        - The quantity transferred
        - The strain gradient (strain at source vs target)
        - A base rate that sets the economy's tempo

    If the transfer RELIEVES strain (flows from abundance to scarcity),
    the cost is discounted.  If it INCREASES strain (drains a struggling
    node), the cost is amplified.

    Returns the Hana cost (always >= 0).
    """
    L_source = lagrangian(source_sv)
    L_target = lagrangian(target_sv)

    # Gradient: positive if source has more abundance than target
    gradient = L_source - L_target

    # Base cost scales with quantity
    base_cost = quantity * base_rate

    # Gradient modifier: flows WITH the gradient are cheaper
    if gradient > 0:
        # Source is healthier — this is a natural flow, discount
        modifier = 1.0 / (1.0 + math.log1p(abs(gradient)))
    else:
        # Source is more strained — this is against the gradient, premium
        modifier = 1.0 + math.log1p(abs(gradient))

    cost = base_cost * modifier
    log.debug(
        "hana_cost_computed",
        gradient=round(gradient, 4),
        modifier=round(modifier, 4),
        cost=round(cost, 4),
    )
    return max(0.0, cost)


def compute_harvest_cost(
    harvester_sv: dict,
    quantity: float,
    resource_abundance: float = 1.0,
    base_rate: float = 1.0,
) -> float:
    """
    Compute the Hana cost of harvesting from the environment.

    Higher abundance → lower cost (plentiful resource).
    Higher quantity → higher cost (diminishing returns via log).
    Strained harvester pays more (don't extract when struggling).
    """
    L_harvester = lagrangian(harvester_sv)

    # Abundance discount
    abundance_factor = 1.0 / max(0.01, resource_abundance)

    # Quantity with diminishing returns
    qty_factor = math.log1p(quantity)

    # Strain penalty: strained nodes pay more to harvest
    strain_penalty = max(1.0, 1.0 - L_harvester) if L_harvester < 0 else 1.0

    cost = qty_factor * abundance_factor * strain_penalty * base_rate
    return max(0.0, cost)


# ---------------------------------------------------------------------------
# Transaction ledger integration
# ---------------------------------------------------------------------------

class HanaLedger:
    """
    Manages Hana transactions with temporal ledger and FalkorDB integration.
    Thread-safe via the underlying ledger and graph layers.
    """

    def __init__(self, temporal_ledger=None, falkor_graph=None, kapu_registry=None, inventories: dict | None = None):
        self._ledger = temporal_ledger
        self._graph = falkor_graph
        self._kapu = kapu_registry
        self._pending: dict[str, HanaTransaction] = {}
        # node_id → Inventory mapping for debit/credit on execute
        self._inventories: dict = inventories or {}

    def register_inventory(self, node_id: str, inventory) -> None:
        """Register a node's inventory for debit/credit on transaction execute."""
        self._inventories[node_id] = inventory

    def propose_transfer(
        self,
        source_sv: dict,
        target_sv: dict,
        source_node: str,
        target_node: str,
        resource: str,
        quantity: float,
    ) -> HanaTransaction:
        """Propose a resource transfer and compute its Hana cost."""
        hana_cost = compute_hana_cost(source_sv, target_sv, quantity)
        L_before = lagrangian(source_sv) + lagrangian(target_sv)

        tx = HanaTransaction(
            tx_type=TransactionType.TRANSFER,
            source_node=source_node,
            target_node=target_node,
            resource=resource,
            quantity=quantity,
            hana_cost=hana_cost,
            lagrangian_before=L_before,
        )

        # Kapu check
        if self._kapu:
            ok, violations = self._kapu.check_all(
                source_sv,
                {
                    "energy_delta_w": -hana_cost,
                    "outflow_qty": quantity,
                    "resource": resource,
                },
            )
            if not ok:
                tx.status = TransactionStatus.REJECTED
                tx.metadata["violations"] = violations
                log.warning("hana_tx_rejected", tx_id=tx.tx_id, violations=violations)
                return tx

        tx.status = TransactionStatus.APPROVED
        self._pending[tx.tx_id] = tx
        log.info(
            "hana_tx_proposed",
            tx_id=tx.tx_id,
            resource=resource,
            qty=quantity,
            hana_cost=round(hana_cost, 4),
        )
        return tx

    def propose_harvest(
        self,
        harvester_sv: dict,
        harvester_node: str,
        resource: str,
        quantity: float,
        resource_abundance: float = 1.0,
    ) -> HanaTransaction:
        """Propose a resource harvest from the environment."""
        hana_cost = compute_harvest_cost(
            harvester_sv, quantity, resource_abundance,
        )

        tx = HanaTransaction(
            tx_type=TransactionType.HARVEST,
            source_node="environment",
            target_node=harvester_node,
            resource=resource,
            quantity=quantity,
            hana_cost=hana_cost,
            lagrangian_before=lagrangian(harvester_sv),
        )

        # Kapu check
        if self._kapu:
            ok, violations = self._kapu.check_all(
                harvester_sv,
                {"harvest_qty": quantity, "resource": resource},
            )
            if not ok:
                tx.status = TransactionStatus.REJECTED
                tx.metadata["violations"] = violations
                return tx

        tx.status = TransactionStatus.APPROVED
        self._pending[tx.tx_id] = tx
        return tx

    def execute(self, tx_id: str) -> HanaTransaction | None:
        """Execute a pending transaction."""
        tx = self._pending.pop(tx_id, None)
        if not tx:
            log.warning("hana_tx_not_found", tx_id=tx_id)
            return None

        if tx.status not in (TransactionStatus.APPROVED, TransactionStatus.WITNESSED):
            log.warning("hana_tx_not_executable", tx_id=tx_id, status=tx.status.value)
            return tx

        tx.status = TransactionStatus.EXECUTED
        tx.executed_at = time.time()

        # Debit/credit inventories if registered
        if tx.tx_type == TransactionType.TRANSFER:
            src_inv = self._inventories.get(tx.source_node)
            dst_inv = self._inventories.get(tx.target_node)
            if src_inv:
                actual_withdrawn = src_inv.withdraw(tx.resource, tx.quantity)
                log.info("hana_inventory_withdraw", node=tx.source_node,
                         resource=tx.resource, qty=actual_withdrawn)
            if dst_inv:
                actual_deposited = dst_inv.deposit(tx.resource, tx.quantity)
                log.info("hana_inventory_deposit", node=tx.target_node,
                         resource=tx.resource, qty=actual_deposited)
        elif tx.tx_type == TransactionType.HARVEST:
            dst_inv = self._inventories.get(tx.target_node)
            if dst_inv:
                actual_deposited = dst_inv.deposit(tx.resource, tx.quantity)
                log.info("hana_inventory_harvest_deposit", node=tx.target_node,
                         resource=tx.resource, qty=actual_deposited)

        # Record in temporal ledger
        if self._ledger:
            from core.temporal_ledger import LedgerEntry
            self._ledger.append(LedgerEntry(
                entry_type=tx.tx_type.value,
                source_node=tx.source_node,
                target_node=tx.target_node,
                action=f"hana_{tx.tx_type.value}",
                resource=tx.resource,
                quantity=tx.quantity,
                hana_cost=tx.hana_cost,
                lagrangian=tx.lagrangian_before,
                witness_id=tx.witness_id,
                payload={
                    "tx_id": tx.tx_id,
                    "L_before": tx.lagrangian_before,
                },
            ))

        # Update supply edge in FalkorDB
        if self._graph and tx.tx_type == TransactionType.TRANSFER:
            self._graph.upsert_supply(
                src_id=tx.source_node,
                dst_id=tx.target_node,
                resource=tx.resource,
                qty=tx.quantity,
                hana_cost=tx.hana_cost,
            )

        log.info(
            "hana_tx_executed",
            tx_id=tx.tx_id,
            type=tx.tx_type.value,
            resource=tx.resource,
            qty=tx.quantity,
            hana_cost=round(tx.hana_cost, 4),
        )
        return tx

    def expire_stale(self, max_age_sec: float = 300.0) -> int:
        """Expire pending transactions older than max_age."""
        now = time.time()
        expired = []
        for tx_id, tx in self._pending.items():
            if now - tx.proposed_at > max_age_sec:
                tx.status = TransactionStatus.EXPIRED
                expired.append(tx_id)
        for tx_id in expired:
            del self._pending[tx_id]
        return len(expired)

    @property
    def pending_count(self) -> int:
        return len(self._pending)
