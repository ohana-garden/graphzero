
"""core/validity_policy.py

Graph-stored validity policy.

We keep the enforcement kernel outside the graph, but store the *policy data*
inside the graph so it can be inspected and evolved (under Class C / SYSTEM).

Policy is stored as a single node:
  (:ValidityPolicy {id:'default', protected_labels_json, class_map_json})

Where:
  protected_labels_json: JSON list[str]
  class_map_json: JSON map[str, 'A'|'B'|'C'] for label -> required class
"""

from __future__ import annotations

import json
from typing import Dict, List, Optional, Tuple

from core.validity import (
    Certificate,
    CertificateClass,
    Mutation,
    Provenance,
    ProvenanceType,
)

DEFAULT_PROTECTED = [
    "Agent","Capability","Constraint","Objective","PlanTemplate","TaskTemplate","Kapu",
    "TaskKind","Op","ValidityPolicy",
]

DEFAULT_CLASS_MAP = {
    # protected / topology / policy
    "Agent":"C","Capability":"C","Constraint":"C","Objective":"C","PlanTemplate":"C","TaskTemplate":"C","Kapu":"C",
    "TaskKind":"C","Op":"C","ValidityPolicy":"C",
    # transactional
    "Shipment":"B","HanaTransaction":"B",
    # default: A
}


def system_cert() -> Certificate:
    return Certificate(
        cclass=CertificateClass.C,
        provenance=Provenance(ptype=ProvenanceType.SYSTEM, by="system"),
        kuleana=None,
        witness_ids=("system",),
    )


def seed_validity_policy(fg, policy_id: str = "default") -> None:
    cert = system_cert()
    mut = Mutation(
        description="seed_validity_policy",
        cypher="""
            MERGE (p:ValidityPolicy {id:$id})
            ON CREATE SET p.created_ms=timestamp()
            SET p.protected_labels_json=$protected,
                p.class_map_json=$class_map
            RETURN p.id AS id
        """,
        params={
            "id": policy_id,
            "protected": json.dumps(DEFAULT_PROTECTED),
            "class_map": json.dumps(DEFAULT_CLASS_MAP),
        },
        provenance=Provenance(ptype=ProvenanceType.SYSTEM, by="system"),
        declared_labels_touched=("ValidityPolicy",),
    )
    fg.apply_mutation(mut, certificate=cert)


def load_validity_policy(fg, policy_id: str = "default") -> Tuple[List[str], Dict[str, str]]:
    cypher = """
        MATCH (p:ValidityPolicy {id:$id})
        RETURN p.protected_labels_json AS protected, p.class_map_json AS class_map
    """
    rows = fg.query(cypher, {"id": policy_id})
    if not rows:
        return (DEFAULT_PROTECTED, DEFAULT_CLASS_MAP)
    r = rows[0]
    prot = DEFAULT_PROTECTED
    cmap = DEFAULT_CLASS_MAP
    try:
        if r.get("protected"):
            prot = json.loads(r["protected"])
    except Exception:
        prot = DEFAULT_PROTECTED
    try:
        if r.get("class_map"):
            cmap = json.loads(r["class_map"])
    except Exception:
        cmap = DEFAULT_CLASS_MAP
    return (prot, cmap)
