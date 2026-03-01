"""agents/evolve_graph.py

Graph-space evolution.

Unlike agents/evolve.py (AST mutation), this module mutates *agent subgraphs*.

It emits Cypher operations that:
  - add/remove capabilities
  - adjust objective weights
  - swap task templates

In offline tests, these operations spill into FalkorGraph's SpillQueue.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Dict, List, Tuple

from core.falkor_schema import FalkorGraph
from core.validity import Mutation, Provenance, ProvenanceType


@dataclass
class GraphMutation:
    description: str
    cypher_ops: List[Tuple[str, Dict]]


class GraphEvolver:
    """Mutate an agent's definition in graph space."""

    def __init__(self, agent_id: str, rng: random.Random | None = None):
        self.agent_id = agent_id
        self.rng = rng or random.Random()

    def propose_mutation(self) -> GraphMutation:
        """Create a candidate mutation as a set of Cypher operations."""

        choice = self.rng.choice(["add_capability", "tune_objective"])

        if choice == "add_capability":
            cap_kind = self.rng.choice(["balance_supply", "alert_witness", "reroute"])
            cap_id = f"{self.agent_id}::cap::{cap_kind}::{self.rng.randint(1000,9999)}"
            return GraphMutation(
                description=f"Add capability {cap_kind}",
                cypher_ops=[
                    (
                        """
MATCH (a:Agent {id: $agent_id})
MERGE (c:Capability {id: $cap_id})
SET c.kind = $kind,
    c.params = $params,
    c.updated_at = timestamp()
MERGE (a)-[:HAS_CAPABILITY]->(c)
RETURN c
""".strip(),
                        {"agent_id": self.agent_id, "cap_id": cap_id, "kind": cap_kind, "params": {}},
                    )
                ],
            )

        # tune objective weight
        oid = f"{self.agent_id}::obj::lagrangian_strain"
        delta = self.rng.uniform(-0.25, 0.25)
        return GraphMutation(
            description=f"Tune objective weight by {delta:+.3f}",
            cypher_ops=[
                (
                    """
MATCH (:Agent {id: $agent_id})-[:PURSUES]->(o:Objective {id: $oid})
SET o.weight = coalesce(o.weight, 1.0) + $delta,
    o.updated_at = timestamp()
RETURN o
""".strip(),
                    {"agent_id": self.agent_id, "oid": oid, "delta": delta},
                )
            ],
        )

    def apply(self, fg: FalkorGraph, mutation: GraphMutation, certificate=None) -> int:
        """Apply a mutation by executing its Cypher ops.

        Returns number of operations executed (or spilled if offline).
        """

        count = 0
        for cypher, params in mutation.cypher_ops:
            m = Mutation(
                description=mutation.description,
                cypher=cypher,
                params=params,
                provenance=Provenance(ProvenanceType.INFERENCE, by=self.agent_id),
                declared_labels_touched=("Agent", "Capability", "Constraint", "Objective", "PlanTemplate", "TaskTemplate"),
            )
            fg.apply_mutation(m, certificate=certificate)
            count += 1
        return count
