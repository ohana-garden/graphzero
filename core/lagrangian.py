"""
Graph Zero — Lagrangian Fitness Function

All agentic routing decisions optimize:

    L = K_tau - V

Where:
    K_tau  = Kinetic flow / abundance (resource throughput, connectivity,
             energy surplus — things we want to MAXIMIZE)
    V      = Systemic strain / friction (unmet demand, broken links,
             energy deficit — things we want to MINIMIZE)

The Lagrangian L is computed per-node and per-edge, then aggregated
across the visible subgraph to produce a scalar fitness score that
the agent topology compiler uses to rank candidate action plans.

All inputs are state-vector dicts (the same sub-100-byte payloads
that travel over the mesh).  No raw sensor data ever reaches this layer.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import structlog

log = structlog.get_logger("graph_zero.core.lagrangian")


# ---------------------------------------------------------------------------
# Kinetic & Potential metric extractors
# ---------------------------------------------------------------------------

@dataclass
class KineticMetrics:
    """Positive-valence indicators (maximize these)."""
    resource_throughput: float = 0.0   # units/sec flowing through node
    connectivity_score: float = 0.0    # count of active proximity edges
    energy_surplus_w: float = 0.0      # watts above survival threshold
    supply_fulfillment: float = 0.0    # fraction of demand met [0..1]


@dataclass
class PotentialMetrics:
    """Negative-valence indicators (minimize these)."""
    unmet_demand: float = 0.0          # units of resource requested but unfilled
    broken_links: float = 0.0          # count of expected edges that are missing
    energy_deficit_w: float = 0.0      # watts below survival threshold
    latency_penalty: float = 0.0       # message round-trip lag in seconds


def extract_kinetic(sv: dict) -> KineticMetrics:
    """
    Pull kinetic metrics from a node's state-vector.
    Missing keys default to 0 — a degraded node should not crash the
    physics engine.
    """
    return KineticMetrics(
        resource_throughput=float(sv.get("throughput", 0.0)),
        connectivity_score=float(sv.get("conn", 0.0)),
        energy_surplus_w=max(0.0, float(sv.get("energy_w", 0.0)) - float(sv.get("energy_min_w", 0.0))),
        supply_fulfillment=float(sv.get("fulfillment", 0.0)),
    )


def extract_potential(sv: dict) -> PotentialMetrics:
    """Pull potential (strain) metrics from a node's state-vector."""
    return PotentialMetrics(
        unmet_demand=float(sv.get("unmet", 0.0)),
        broken_links=float(sv.get("broken", 0.0)),
        energy_deficit_w=max(0.0, float(sv.get("energy_min_w", 0.0)) - float(sv.get("energy_w", 0.0))),
        latency_penalty=float(sv.get("latency", 0.0)),
    )


# ---------------------------------------------------------------------------
# Core Lagrangian computation
# ---------------------------------------------------------------------------

def compute_kinetic(km: KineticMetrics, weight: float = 1.0) -> float:
    """
    K_tau = weighted sum of kinetic indicators.
    Uses log(1+x) for throughput to prevent runaway dominance by
    high-volume nodes.
    """
    k = (
        math.log1p(km.resource_throughput) * 0.3
        + km.connectivity_score * 0.25
        + math.log1p(km.energy_surplus_w) * 0.25
        + km.supply_fulfillment * 0.2
    )
    return k * weight


def compute_potential(pm: PotentialMetrics, weight: float = 1.0) -> float:
    """
    V = weighted sum of strain indicators.
    Uses log(1+x) for demand/deficit to keep the gradient stable
    even when a node is in deep crisis.
    """
    v = (
        math.log1p(pm.unmet_demand) * 0.3
        + pm.broken_links * 0.25
        + math.log1p(pm.energy_deficit_w) * 0.25
        + pm.latency_penalty * 0.2
    )
    return v * weight


def lagrangian(
    sv: dict,
    kinetic_weight: float = 1.0,
    strain_weight: float = 1.0,
) -> float:
    """
    Compute L = K_tau - V for a single node state-vector.

    Positive L  → node is thriving (net abundance).
    Negative L  → node is strained (net friction).
    Zero        → equilibrium.
    """
    km = extract_kinetic(sv)
    pm = extract_potential(sv)
    k = compute_kinetic(km, kinetic_weight)
    v = compute_potential(pm, strain_weight)
    L = k - v
    log.debug(
        "lagrangian_computed",
        node=sv.get("node_id", "?"),
        K=round(k, 4),
        V=round(v, 4),
        L=round(L, 4),
    )
    return L


# ---------------------------------------------------------------------------
# Subgraph aggregation
# ---------------------------------------------------------------------------

def subgraph_lagrangian(
    state_vectors: list[dict],
    kinetic_weight: float = 1.0,
    strain_weight: float = 1.0,
) -> float:
    """
    Aggregate Lagrangian across all visible nodes in the local subgraph.
    This is the top-level scalar the agent topology compiler optimizes.
    """
    if not state_vectors:
        return 0.0
    total = sum(
        lagrangian(sv, kinetic_weight, strain_weight)
        for sv in state_vectors
    )
    avg = total / len(state_vectors)
    log.info(
        "subgraph_lagrangian",
        node_count=len(state_vectors),
        total=round(total, 4),
        avg=round(avg, 4),
    )
    return total


# ---------------------------------------------------------------------------
# Gradient: which node needs help most?
# ---------------------------------------------------------------------------

def rank_by_strain(
    state_vectors: list[dict],
    kinetic_weight: float = 1.0,
    strain_weight: float = 1.0,
) -> list[tuple[str, float]]:
    """
    Return nodes sorted by ascending L (most strained first).
    The agent uses this to decide where to route resources.
    """
    scored = []
    for sv in state_vectors:
        node_id = sv.get("node_id", "unknown")
        L = lagrangian(sv, kinetic_weight, strain_weight)
        scored.append((node_id, L))
    scored.sort(key=lambda x: x[1])
    return scored
