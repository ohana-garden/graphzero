"""agents/task_kinds.py

Graph-defined task kinds -> executable task functions.

This module is the *bridge* between topology (data) and runtime (code).

Principle
---------
The graph declares *what* tasks exist (TaskTemplates). The runtime provides
implementations for known task kinds. Unknown kinds are treated as inert.

Executors return dict updates that are merged into the DAG context. Some
executors also emit `core.validity.Mutation` objects under keys:
  - "mutation"  (single)
  - "mutations" (list)

Those mutations are applied through FalkorGraph.apply_mutation(), which
enforces the One Gate validity predicate.
"""

from __future__ import annotations

import time
import uuid
from typing import Any, Dict, Optional

from core.kuleana import Proposal, Role, SigningKey, VerifyKey
from core.validity import (
    Certificate,
    CertificateClass,
    KuleanaProof,
    Mutation,
    Provenance,
    ProvenanceType,
)


def _now_ms() -> int:
    return int(time.time() * 1000)


def task_propose_transfer(ctx: dict, params: Dict[str, Any]) -> dict:
    """Create a Kuleana Proposal describing a resource transfer."""

    source = params.get("source_id") or ctx.get("source_id") or ""
    target = params.get("target_id") or ctx.get("target_id") or ""
    resource = params.get("resource") or ctx.get("resource") or "food"
    qty = float(params.get("quantity") or ctx.get("transfer_qty") or ctx.get("requested_qty") or 0.0)

    proposal = Proposal(
        action="transfer",
        affected_nodes=[n for n in (source, target) if n],
        lagrangian_delta=float(params.get("lagrangian_delta") or 0.0),
        proposed_by=str(ctx.get("node_id") or "node"),
        params={"source": source, "target": target, "resource": resource, "qty": qty},
    )

    return {
        "proposal": proposal,
        "proposed_change": {"resource": resource, "outflow_qty": qty},
        "transfer_qty": qty,
        "source_id": source,
        "target_id": target,
        "resource": resource,
    }


def task_verify_witness(ctx: dict, params: Dict[str, Any]) -> dict:
    """Produce a Certificate using Kuleana witness proof.

    For v4, tests provide a SigningKey in context under:
      - witness_signing_key
      - witness_id
      - witness_role
    """

    proposal: Optional[Proposal] = ctx.get("proposal")
    if proposal is None:
        return {"certificate_error": "missing_proposal"}

    # Pull witness config from context/params.
    signing_key: Optional[SigningKey] = ctx.get("witness_signing_key")
    witness_id = params.get("witness_id") or ctx.get("witness_id") or "witness"
    witness_role_val = params.get("witness_role") or ctx.get("witness_role") or Role.MAHIAI.value
    try:
        witness_role = Role(witness_role_val)
    except Exception:
        witness_role = Role.MAHIAI

    if signing_key is None:
        # Allow SYSTEM certificate shortcut if explicitly provided.
        sys_cert = ctx.get("system_certificate")
        if isinstance(sys_cert, Certificate):
            return {"certificate": sys_cert}
        return {"certificate_error": "missing_witness_signing_key"}

    witness_sig = signing_key.sign(proposal)
    verify_key = VerifyKey(signing_key.verify_key_bytes)
    proof = KuleanaProof(proposal=proposal, witness=witness_sig, verify_key=verify_key)

    # Choose certificate class.
    cls = params.get("certificate_class") or ctx.get("certificate_class") or "B"
    cclass = CertificateClass(cls) if cls in ("A", "B", "C") else CertificateClass.B

    cert = Certificate(
        cclass=cclass,
        provenance=Provenance(ProvenanceType.WITNESS, by=ctx.get("node_id") or "node"),
        kuleana=proof,
        witness_ids=(witness_id,),
    )

    return {"certificate": cert}


SHIPMENT_MUTATION_CYPHER = """
MERGE (s:Shipment {id: $sid})
SET s.source = $source,
    s.target = $target,
    s.resource = $resource,
    s.qty = $qty,
    s.proposed_by = $proposed_by,
    s.proposal_ts = $proposal_ts,
    s.updated_at = timestamp()
RETURN s
""".strip()


def task_execute_transfer(ctx: dict, params: Dict[str, Any]) -> dict:
    """Emit a Shipment mutation (Class B) representing the execution."""

    proposal: Optional[Proposal] = ctx.get("proposal")
    source = params.get("source_id") or ctx.get("source_id") or ""
    target = params.get("target_id") or ctx.get("target_id") or ""
    resource = params.get("resource") or ctx.get("resource") or "food"
    qty = float(params.get("quantity") or ctx.get("transfer_qty") or 0.0)

    m = Mutation(
        description="execute_transfer:shipment",
        cypher=SHIPMENT_MUTATION_CYPHER,
        params={
            "sid": f"ship::{uuid.uuid4().hex[:12]}",
            "source": source,
            "target": target,
            "resource": resource,
            "qty": qty,
            "proposed_by": getattr(proposal, "proposed_by", ""),
            "proposal_ts": getattr(proposal, "timestamp", 0.0),
        },
        provenance=Provenance(ProvenanceType.INFERENCE, by=ctx.get("node_id") or "node"),
        declared_labels_touched=("Shipment",),
    )

    # Task can demand a certificate.
    requires = bool(params.get("requires_certificate", True))
    return {"mutation": m, "requires_certificate": requires}


def task_log_episode(ctx: dict, params: Dict[str, Any]) -> dict:
    """A no-op placeholder (temporal ledger hook lives elsewhere)."""

    return {"episode_logged": True, "episode_at": _now_ms()}


TASK_KIND_EXECUTORS = {
    "propose_transfer": task_propose_transfer,
    "verify_witness": task_verify_witness,
    "execute_transfer": task_execute_transfer,
    "log_episode": task_log_episode,
}
