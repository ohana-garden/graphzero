"""
Graph Zero — Kuleana Protocol (Semantic Veto)

The AI can PROPOSE topological state changes, but critical physical
actions require a cryptographic [WITNESS] signature from a human
node holding the correct Role (R) metric tensor.

Uses Ed25519 (via stdlib hashlib + the PyNaCl / nacl library for
signing).  Falls back to HMAC-SHA256 if nacl is unavailable, with
a loud warning — HMAC mode is for dev/testing only.

Witness flow:
    1. Agent builds a Proposal (action + affected nodes + Lagrangian delta)
    2. Proposal is serialized to canonical msgpack bytes
    3. Human with the correct Role signs the bytes with their Ed25519 key
    4. verify_witness() checks signature + role match before execution
"""

from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass, field
from enum import Enum

import msgpack
import structlog

log = structlog.get_logger("graph_zero.core.kuleana")

# ---------------------------------------------------------------------------
# Roles — the R metric tensor simplified to an enum for V1
# ---------------------------------------------------------------------------

class Role(Enum):
    """
    Kuleana roles.  Each maps to a domain of physical responsibility.
    A witness signature is only valid if the signer holds the role
    required by the proposal.
    """
    KONOHIKI = "konohiki"       # land/water resource steward
    LAWAIA = "lawaia"           # fisherman / ocean steward
    MAHIAI = "mahiai"           # farmer / garden steward
    KAHUNA = "kahuna"           # specialist / engineer
    ALII = "alii"              # chief / emergency override


# Map action categories → required role
ACTION_ROLE_MAP: dict[str, Role] = {
    "release_water": Role.KONOHIKI,
    "harvest_fish": Role.LAWAIA,
    "harvest_crop": Role.MAHIAI,
    "modify_infrastructure": Role.KAHUNA,
    "emergency_override": Role.ALII,
    "route_supply": Role.KONOHIKI,
    "deploy_boat": Role.LAWAIA,
    "adjust_energy": Role.KAHUNA,
}


# ---------------------------------------------------------------------------
# Proposal dataclass
# ---------------------------------------------------------------------------

@dataclass
class Proposal:
    action: str                          # key into ACTION_ROLE_MAP
    affected_nodes: list[str]            # node_ids touched
    lagrangian_delta: float              # expected change in L
    proposed_by: str                     # agent or node ID
    timestamp: float = field(default_factory=time.time)
    params: dict = field(default_factory=dict)  # action-specific payload

    def canonical_bytes(self) -> bytes:
        """
        Deterministic serialization for signing.
        msgpack with sorted keys guarantees identical bytes
        regardless of dict insertion order.
        """
        obj = {
            "a": self.action,
            "n": sorted(self.affected_nodes),
            "d": round(self.lagrangian_delta, 6),
            "p": self.proposed_by,
            "t": self.timestamp,
            "x": self.params,
        }
        return msgpack.packb(obj, use_bin_type=True)

    @property
    def required_role(self) -> Role | None:
        return ACTION_ROLE_MAP.get(self.action)


# ---------------------------------------------------------------------------
# Witness signature
# ---------------------------------------------------------------------------

@dataclass
class WitnessSignature:
    signer_id: str           # human node ID
    role: Role               # role the signer claims
    signature: bytes         # Ed25519 sig or HMAC digest
    signed_at: float = field(default_factory=time.time)


# ---------------------------------------------------------------------------
# Signing backends
# ---------------------------------------------------------------------------

_NACL_AVAILABLE = False
try:
    import nacl.signing
    import nacl.encoding
    _NACL_AVAILABLE = True
except ImportError:
    log.warning("nacl_unavailable", hint="pip install pynacl — falling back to HMAC-SHA256 (dev only)")


class SigningKey:
    """
    Wraps either an Ed25519 signing key (production) or an
    HMAC shared secret (dev fallback).
    """

    def __init__(self, secret: bytes, signer_id: str, role: Role):
        self.signer_id = signer_id
        self.role = role
        self._secret = secret

        if _NACL_AVAILABLE:
            # secret must be 32 bytes for Ed25519
            seed = hashlib.sha256(secret).digest()
            self._nacl_key = nacl.signing.SigningKey(seed)
            self._verify_key = self._nacl_key.verify_key
        else:
            self._nacl_key = None
            self._verify_key = None

    def sign(self, proposal: Proposal) -> WitnessSignature:
        data = proposal.canonical_bytes()
        if self._nacl_key:
            signed = self._nacl_key.sign(data)
            sig_bytes = signed.signature
        else:
            sig_bytes = hmac.new(self._secret, data, hashlib.sha256).digest()

        log.info(
            "proposal_signed",
            signer=self.signer_id,
            role=self.role.value,
            action=proposal.action,
        )
        return WitnessSignature(
            signer_id=self.signer_id,
            role=self.role,
            signature=sig_bytes,
        )

    @property
    def verify_key_bytes(self) -> bytes:
        if self._verify_key:
            return self._verify_key.encode()
        # HMAC fallback: the "verify key" is just the secret
        return self._secret


class VerifyKey:
    """Wraps verification of a witness signature."""

    def __init__(self, public_bytes: bytes, use_hmac_secret: bytes | None = None):
        self._hmac_secret = use_hmac_secret
        self._nacl_vk = None
        if _NACL_AVAILABLE and use_hmac_secret is None:
            self._nacl_vk = nacl.signing.VerifyKey(public_bytes)

    def verify(self, proposal: Proposal, signature: bytes) -> bool:
        data = proposal.canonical_bytes()
        if self._nacl_vk:
            try:
                self._nacl_vk.verify(data, signature)
                return True
            except nacl.exceptions.BadSignatureError:
                return False
        elif self._hmac_secret:
            expected = hmac.new(self._hmac_secret, data, hashlib.sha256).digest()
            return hmac.compare_digest(expected, signature)
        return False


# ---------------------------------------------------------------------------
# High-level verification: role check + signature check
# ---------------------------------------------------------------------------

def verify_witness(
    proposal: Proposal,
    witness: WitnessSignature,
    verify_key: VerifyKey,
) -> tuple[bool, str]:
    """
    Full Kuleana verification:
      1. Does the proposal require a witness?
      2. Does the signer hold the correct role?
      3. Is the cryptographic signature valid?

    Returns (ok, reason).
    """
    required = proposal.required_role
    if required is None:
        log.info("kuleana_no_role_required", action=proposal.action)
        return True, "no_witness_required"

    if witness.role != required:
        log.warning(
            "kuleana_role_mismatch",
            required=required.value,
            provided=witness.role.value,
            signer=witness.signer_id,
        )
        return False, f"role_mismatch: need {required.value}, got {witness.role.value}"

    if not verify_key.verify(proposal, witness.signature):
        log.warning(
            "kuleana_bad_signature",
            signer=witness.signer_id,
            action=proposal.action,
        )
        return False, "invalid_signature"

    log.info(
        "kuleana_verified",
        signer=witness.signer_id,
        role=witness.role.value,
        action=proposal.action,
    )
    return True, "verified"


# ---------------------------------------------------------------------------
# Crisis Escalation Protocol
# ---------------------------------------------------------------------------

# Escalation hierarchy: when lower roles can't resolve, escalate up
ESCALATION_CHAIN: list[Role] = [
    Role.MAHIAI,    # farmer — handles garden-level issues
    Role.LAWAIA,    # fisherman — handles ocean-level issues
    Role.KONOHIKI,  # steward — handles land/water resource decisions
    Role.KAHUNA,    # specialist — handles technical/infrastructure
    Role.ALII,      # chief — emergency override, last resort
]


@dataclass
class EscalationLevel:
    """Tracks the current escalation state for a crisis."""
    crisis_id: str
    crisis_node: str
    crisis_type: str
    current_level: int = 0  # index into ESCALATION_CHAIN
    lagrangian_at_start: float = 0.0
    started_at: float = field(default_factory=time.time)
    escalated_at: float = 0.0
    resolved: bool = False
    witness_ids: list[str] = field(default_factory=list)

    @property
    def current_role(self) -> Role:
        idx = min(self.current_level, len(ESCALATION_CHAIN) - 1)
        return ESCALATION_CHAIN[idx]

    @property
    def is_max_escalation(self) -> bool:
        return self.current_level >= len(ESCALATION_CHAIN) - 1


class EscalationManager:
    """
    Manages crisis escalation through the Kuleana hierarchy.

    When a node's Lagrangian drops below critical thresholds,
    the escalation manager progressively involves higher-authority
    roles until the crisis is resolved.

    Thresholds:
        L < -0.5  → MAHIAI/LAWAIA (local steward)
        L < -1.5  → KONOHIKI (resource steward)
        L < -3.0  → KAHUNA (specialist)
        L < -5.0  → ALII (emergency override)
    """

    LEVEL_THRESHOLDS = [-0.5, -1.5, -3.0, -5.0, -10.0]

    def __init__(self):
        self._active: dict[str, EscalationLevel] = {}
        self._history: list[EscalationLevel] = []

    def evaluate(
        self, crisis_id: str, crisis_node: str, crisis_type: str, current_L: float,
    ) -> EscalationLevel:
        """
        Evaluate a crisis and determine the appropriate escalation level.
        Creates a new escalation or escalates an existing one.
        """
        if crisis_id in self._active:
            esc = self._active[crisis_id]
            # Check if we need to escalate further
            target_level = self._level_for_lagrangian(current_L)
            if target_level > esc.current_level:
                old_role = esc.current_role
                esc.current_level = target_level
                esc.escalated_at = time.time()
                log.warning(
                    "crisis_escalated",
                    crisis_id=crisis_id,
                    node=crisis_node,
                    from_role=old_role.value,
                    to_role=esc.current_role.value,
                    L=round(current_L, 4),
                )
            return esc

        # New crisis
        level = self._level_for_lagrangian(current_L)
        esc = EscalationLevel(
            crisis_id=crisis_id,
            crisis_node=crisis_node,
            crisis_type=crisis_type,
            current_level=level,
            lagrangian_at_start=current_L,
        )
        self._active[crisis_id] = esc
        log.info(
            "crisis_opened",
            crisis_id=crisis_id,
            node=crisis_node,
            type=crisis_type,
            level=level,
            role=esc.current_role.value,
            L=round(current_L, 4),
        )
        return esc

    def resolve(self, crisis_id: str, witness_id: str = "") -> EscalationLevel | None:
        """Mark a crisis as resolved."""
        esc = self._active.pop(crisis_id, None)
        if esc:
            esc.resolved = True
            if witness_id:
                esc.witness_ids.append(witness_id)
            self._history.append(esc)
            log.info(
                "crisis_resolved",
                crisis_id=crisis_id,
                node=esc.crisis_node,
                level=esc.current_level,
                witness=witness_id,
            )
        return esc

    def get_active(self) -> list[EscalationLevel]:
        return list(self._active.values())

    def get_history(self, limit: int = 50) -> list[EscalationLevel]:
        return list(self._history[-limit:])

    @property
    def active_count(self) -> int:
        return len(self._active)

    def _level_for_lagrangian(self, L: float) -> int:
        """Determine escalation level from Lagrangian value."""
        level = 0
        for i, threshold in enumerate(self.LEVEL_THRESHOLDS):
            if L < threshold:
                level = i
        return min(level, len(ESCALATION_CHAIN) - 1)
