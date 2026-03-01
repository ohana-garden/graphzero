"""
Graph Zero — Mathematical Kapu (Immutable Boundaries)

Kapu are sacred prohibitions — ecological and moral boundaries that
the AI agent is NEVER allowed to cross, regardless of how attractive
the Lagrangian gradient looks.

These are implemented as immutable graph root nodes in FalkorDB.
The Alpha Evolve engine (AST mutation) checks every candidate
mutation against the Kapu set before allowing execution.

Kapu categories:
    ECOLOGICAL  — e.g. "never harvest more than X from reef Y"
    ENERGY      — e.g. "never drain battery below survival threshold"
    SOCIAL      — e.g. "never route resources away from a node in crisis"
    TEMPORAL    — e.g. "never act on data older than N seconds"

Each Kapu is a predicate function: given a proposed state-vector
change, it returns (allowed: bool, reason: str).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable

import structlog

log = structlog.get_logger("graph_zero.core.kapu")


class KapuCategory(Enum):
    ECOLOGICAL = "ecological"
    ENERGY = "energy"
    SOCIAL = "social"
    TEMPORAL = "temporal"


# The predicate signature: (current_sv, proposed_change) -> (allowed, reason)
KapuPredicate = Callable[[dict, dict], tuple[bool, str]]


@dataclass(frozen=True)
class Kapu:
    """An immutable boundary rule."""
    kapu_id: str
    name: str
    category: KapuCategory
    predicate: KapuPredicate
    description: str = ""


# ---------------------------------------------------------------------------
# Built-in Kapu predicates
# ---------------------------------------------------------------------------

def _energy_survival_floor(current: dict, proposed: dict) -> tuple[bool, str]:
    """Never allow energy to drop below the survival threshold."""
    current_w = float(current.get("energy_w", 0.0))
    min_w = float(current.get("energy_min_w", 10.0))
    delta = float(proposed.get("energy_delta_w", 0.0))
    resulting = current_w + delta
    if resulting < min_w:
        return False, f"energy_below_survival: {resulting:.1f}W < {min_w:.1f}W floor"
    return True, "energy_ok"


def _harvest_cap(current: dict, proposed: dict) -> tuple[bool, str]:
    """Never exceed the sustainable harvest rate for a resource."""
    harvest = float(proposed.get("harvest_qty", 0.0))
    cap = float(current.get("harvest_cap", float("inf")))
    if harvest > cap:
        return False, f"harvest_exceeds_cap: {harvest:.1f} > {cap:.1f}"
    return True, "harvest_ok"


def _no_abandon_crisis(current: dict, proposed: dict) -> tuple[bool, str]:
    """Never route resources AWAY from a node that is in crisis (L < 0)."""
    node_L = float(current.get("lagrangian", 0.0))
    outflow = float(proposed.get("outflow_qty", 0.0))
    if node_L < 0.0 and outflow > 0.0:
        return False, f"cannot_drain_crisis_node: L={node_L:.3f}, outflow={outflow:.1f}"
    return True, "social_ok"


def _stale_data_veto(current: dict, proposed: dict) -> tuple[bool, str]:
    """Never act on a state-vector older than max_age seconds."""
    ts = float(current.get("ts", 0.0))
    max_age = float(current.get("max_data_age_sec", 600.0))
    age = time.time() - ts
    if ts > 0 and age > max_age:
        return False, f"data_too_stale: age={age:.0f}s > max={max_age:.0f}s"
    return True, "temporal_ok"


# ---------------------------------------------------------------------------
# The immutable Kapu registry
# ---------------------------------------------------------------------------

_DEFAULT_KAPU: list[Kapu] = [
    Kapu(
        kapu_id="kapu-energy-floor",
        name="Energy Survival Floor",
        category=KapuCategory.ENERGY,
        predicate=_energy_survival_floor,
        description="Never drain a node below its survival power threshold.",
    ),
    Kapu(
        kapu_id="kapu-harvest-cap",
        name="Sustainable Harvest Cap",
        category=KapuCategory.ECOLOGICAL,
        predicate=_harvest_cap,
        description="Never exceed the sustainable harvest rate.",
    ),
    Kapu(
        kapu_id="kapu-no-abandon",
        name="No Abandon Crisis Node",
        category=KapuCategory.SOCIAL,
        predicate=_no_abandon_crisis,
        description="Never route resources away from a node in crisis.",
    ),
    Kapu(
        kapu_id="kapu-stale-data",
        name="Stale Data Veto",
        category=KapuCategory.TEMPORAL,
        predicate=_stale_data_veto,
        description="Never act on state data older than the threshold.",
    ),
]


class KapuRegistry:
    """
    Immutable set of Kapu boundaries.  The Alpha Evolve engine
    calls check_all() before allowing any proposed state mutation.

    Kapu can be added at startup but NEVER removed at runtime.
    """

    def __init__(self, extra_kapu: list[Kapu] | None = None):
        self._kapu: list[Kapu] = list(_DEFAULT_KAPU)
        if extra_kapu:
            self._kapu.extend(extra_kapu)
        log.info("kapu_registry_init", count=len(self._kapu))

    @property
    def all_kapu(self) -> list[Kapu]:
        return list(self._kapu)

    def add(self, kapu: Kapu) -> None:
        """Add a Kapu at startup.  Cannot be undone."""
        self._kapu.append(kapu)
        log.info("kapu_added", kapu_id=kapu.kapu_id, name=kapu.name)

    def check(
        self, kapu_id: str, current_sv: dict, proposed: dict
    ) -> tuple[bool, str]:
        """Check a single Kapu by ID."""
        for k in self._kapu:
            if k.kapu_id == kapu_id:
                ok, reason = k.predicate(current_sv, proposed)
                if not ok:
                    log.warning("kapu_violated", kapu_id=kapu_id, reason=reason)
                return ok, reason
        return True, "kapu_not_found"

    def check_all(
        self, current_sv: dict, proposed: dict
    ) -> tuple[bool, list[str]]:
        """
        Run every Kapu predicate.  Returns (all_passed, list_of_violations).
        A single violation vetoes the entire mutation.
        """
        violations = []
        for k in self._kapu:
            try:
                ok, reason = k.predicate(current_sv, proposed)
                if not ok:
                    violations.append(f"[{k.kapu_id}] {reason}")
                    log.warning(
                        "kapu_violated",
                        kapu_id=k.kapu_id,
                        reason=reason,
                    )
            except Exception:
                violations.append(f"[{k.kapu_id}] predicate_error")
                log.error(
                    "kapu_predicate_error",
                    kapu_id=k.kapu_id,
                    exc_info=True,
                )

        passed = len(violations) == 0
        if passed:
            log.debug("kapu_all_passed", count=len(self._kapu))
        else:
            log.warning("kapu_check_failed", violations=violations)
        return passed, violations


# Cypher statements to persist Kapu as immutable root nodes in FalkorDB
KAPU_CYPHER_SEED = """
MERGE (k:Kapu {{kapu_id: $kapu_id}})
SET k.name        = $name,
    k.category    = $category,
    k.description = $description,
    k.immutable   = true
RETURN k
"""


def seed_kapu_to_graph(graph, registry: KapuRegistry) -> None:
    """Write Kapu root nodes into FalkorDB.  Safe to call repeatedly."""
    from core.validity import Mutation, Provenance, ProvenanceType

    for k in registry.all_kapu:
        m = Mutation(
            description=f"seed_kapu:{k.kapu_id}",
            cypher=KAPU_CYPHER_SEED,
            params={
                "kapu_id": k.kapu_id,
                "name": k.name,
                "category": k.category.value,
                "description": k.description,
            },
            provenance=Provenance(ProvenanceType.SYSTEM, by="kapu_seed"),
            declared_labels_touched=("Kapu",),
        )
        graph.apply_mutation(m, certificate=None)
    log.info("kapu_seeded_to_graph", count=len(registry.all_kapu))
