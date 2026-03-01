"""core/validity.py

Graph Zero — The One Gate (Validity Predicate)

This module centralizes *all* authorization and safety checks for:
  - graph mutations (Cypher writes)
  - ledger appends

Design goal
-----------
If it changes the world (graph) or the causal record (ledger), it passes
through exactly one predicate.

The implementation here is intentionally V1-practical:
  - it classifies a mutation's write-set via lightweight Cypher heuristics
  - it maps write-sets to certificate requirements (A/B/C)
  - it supports witness-backed Kuleana verification as a first-class proof

This creates an enforceable spine without requiring full-blown consensus.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Iterable, Optional, Set, Tuple

import structlog

from core.kuleana import Proposal, VerifyKey, WitnessSignature, verify_witness

log = structlog.get_logger("graph_zero.core.validity")


class ProvenanceType(Enum):
    SYSTEM = "system"       # bootstrap / trusted runtime
    WITNESS = "witness"     # witnessed by human signer(s)
    INFERENCE = "inference" # derived by agent/model without a human witness


@dataclass(frozen=True)
class Provenance:
    """Where did this mutation come from?"""

    ptype: ProvenanceType
    by: str
    at: float = field(default_factory=time.time)


class CertificateClass(Enum):
    """Authorization strength classes.

    A: Self-asserted (agent/node) / low-risk writes
    B: Single witness (Kuleana-verified) / medium-risk writes
    C: Multi-witness / protected-domain writes
    """

    A = "A"
    B = "B"
    C = "C"


@dataclass
class KuleanaProof:
    """A concrete cryptographic witness proof for a proposal."""

    proposal: Proposal
    witness: WitnessSignature
    verify_key: VerifyKey

    def verify(self) -> Tuple[bool, str]:
        return verify_witness(self.proposal, self.witness, self.verify_key)


@dataclass
class Certificate:
    """Certificate accompanying a mutation."""

    cclass: CertificateClass
    provenance: Provenance
    kuleana: Optional[KuleanaProof] = None
    witness_ids: Tuple[str, ...] = ()


@dataclass(frozen=True)
class Mutation:
    """A single world-changing operation."""

    description: str
    cypher: str
    params: Dict[str, Any]
    provenance: Provenance
    # Optional hint (if known) — used for audits and better classification
    declared_labels_touched: Tuple[str, ...] = ()


# Domains that are considered "protected": changes here require Class C.
# Protected domains: changes here require Class C.
# This is policy data; default is defined here, but it can be overridden at runtime
# by loading a ValidityPolicy node from the graph (see core.validity_policy).
_PROTECTED_LABELS: Set[str] = {
    "Agent",
    "Capability",
    "Constraint",
    "Objective",
    "PlanTemplate",
    "TaskTemplate",
    "Kapu",
    "TaskKind",
    "Op",
    "ValidityPolicy",
}

# Label -> required certificate class. Defaults here; may be overridden at runtime.
_LABEL_CLASS_MAP: Dict[str, str] = {
    "Agent":"C","Capability":"C","Constraint":"C","Objective":"C","PlanTemplate":"C","TaskTemplate":"C","Kapu":"C",
    "TaskKind":"C","Op":"C","ValidityPolicy":"C",
    "Shipment":"B","HanaTransaction":"B",
}

def set_validity_policy(protected_labels: Set[str], label_class_map: Dict[str, str]) -> None:
    global _PROTECTED_LABELS, _LABEL_CLASS_MAP
    _PROTECTED_LABELS = set(protected_labels)
    _LABEL_CLASS_MAP = dict(label_class_map)



RESOURCE_LABELS: Set[str] = {
    # Medium-risk operational domains. Note: we *exclude* the generic
    # :Resource label used for inventory slots, because routine inventory
    # syncing (sensor updates, periodic persistence) must remain Class A.
    # Treat true transactional domains (shipments, work ledgers) as Class B.
    "Inventory",
    "HanaTransaction",
    "Shipment",
}


_LABEL_RE = re.compile(r"\(:\s*([A-Za-z_][A-Za-z0-9_]*)")


def infer_labels_touched(cypher: str) -> Set[str]:
    """Best-effort extraction of labels referenced in a Cypher string.

    We look for patterns like:
      (n:Label)

    This is intentionally conservative: if we can't tell, we return empty
    and rely on declared_labels_touched or fallback policy.
    """

    return set(_LABEL_RE.findall(cypher))


def required_certificate_class(labels_touched: Iterable[str]) -> CertificateClass:
    """Compute required class from the (possibly graph-loaded) label policy."""
    # Default A, upgrade to B/C if any touched label demands it.
    req = CertificateClass.A
    for lab in set(labels_touched):
        cls = _LABEL_CLASS_MAP.get(lab)
        if cls == "C":
            return CertificateClass.C
        if cls == "B":
            req = CertificateClass.B
    # Also treat any protected label as C (in case map omitted).
    if set(labels_touched) & _PROTECTED_LABELS:
        return CertificateClass.C
    return req

def validate_mutation(mutation: Mutation, certificate: Optional[Certificate]) -> Tuple[bool, str, CertificateClass]:
    """The One Gate.

    Returns: (ok, reason, required_class)
    """

    inferred = infer_labels_touched(mutation.cypher)
    declared = set(mutation.declared_labels_touched)
    labels = inferred | declared
    req = required_certificate_class(labels)

    # System provenance can bypass certificate requirements, but is still logged.
    if mutation.provenance.ptype == ProvenanceType.SYSTEM:
        log.info("validity_system_bypass", req=req.value, labels=sorted(labels), desc=mutation.description)
        return True, "system_bypass", req

    # Class A is self-asserted: certificate is optional.
    if certificate is None:
        if req == CertificateClass.A:
            log.info("validity_allow_class_a_without_certificate", labels=sorted(labels), desc=mutation.description)
            return True, "ok_class_a_no_certificate", req
        return False, f"missing_certificate_required_{req.value}", req

    # Class comparison: A < B < C
    order = {CertificateClass.A: 1, CertificateClass.B: 2, CertificateClass.C: 3}
    if order[certificate.cclass] < order[req]:
        return False, f"insufficient_certificate_have_{certificate.cclass.value}_need_{req.value}", req

    # Provenance/cert alignment
    if certificate.provenance.by != mutation.provenance.by:
        return False, "certificate_provenance_mismatch", req

    # Trusted runtime certificates (SYSTEM) can bypass witness requirements.
    if certificate.provenance.ptype == ProvenanceType.SYSTEM:
        log.info("validity_certificate_system_bypass", req=req.value, desc=mutation.description)
        return True, "system_certificate_bypass", req

    # Witness requirements
    if req in (CertificateClass.B, CertificateClass.C):
        if certificate.kuleana is None:
            return False, "missing_kuleana_proof", req
        ok, reason = certificate.kuleana.verify()
        if not ok:
            return False, f"kuleana_invalid:{reason}", req

    # Multi-witness requirement for Class C (V1 rule)
    if req == CertificateClass.C:
        # Require at least 2 witness IDs, unless ALII override is used.
        # We treat ALII override as "emergency_override" proposal action.
        wids = set(certificate.witness_ids or ())
        if len(wids) < 2 and (certificate.kuleana and certificate.kuleana.proposal.action != "emergency_override"):
            return False, "insufficient_witness_quorum_for_C", req

    return True, "ok", req
