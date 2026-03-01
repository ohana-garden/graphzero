"""Tests for core/kuleana.py — Kuleana witness protocol."""

from core.kuleana import (
    ACTION_ROLE_MAP,
    Proposal,
    Role,
    SigningKey,
    VerifyKey,
    _NACL_AVAILABLE,
    verify_witness,
)


def _make_key(signer_id: str, role: Role):
    secret = f"test-secret-{signer_id}".encode()
    return SigningKey(secret, signer_id, role)


def _make_verify_key(signing_key: SigningKey) -> VerifyKey:
    """Build the correct VerifyKey depending on NaCl availability."""
    if _NACL_AVAILABLE:
        return VerifyKey(signing_key.verify_key_bytes)
    else:
        return VerifyKey(signing_key.verify_key_bytes, use_hmac_secret=signing_key._secret)


def test_sign_and_verify():
    """A correct role + valid signature should verify."""
    key = _make_key("konohiki-001", Role.KONOHIKI)
    proposal = Proposal(
        action="release_water",
        affected_nodes=["garden-001"],
        lagrangian_delta=0.5,
        proposed_by="agent-001",
    )
    witness = key.sign(proposal)
    vk = _make_verify_key(key)
    ok, reason = verify_witness(proposal, witness, vk)
    assert ok, f"Should verify, got: {reason}"


def test_wrong_role_rejected():
    """A signer with the wrong role should be rejected."""
    key = _make_key("farmer-001", Role.MAHIAI)
    proposal = Proposal(
        action="release_water",  # requires KONOHIKI
        affected_nodes=["garden-001"],
        lagrangian_delta=0.5,
        proposed_by="agent-001",
    )
    witness = key.sign(proposal)
    vk = _make_verify_key(key)
    ok, reason = verify_witness(proposal, witness, vk)
    assert not ok
    assert "role_mismatch" in reason


def test_tampered_proposal_rejected():
    """If the proposal is modified after signing, verification fails."""
    key = _make_key("konohiki-001", Role.KONOHIKI)
    proposal = Proposal(
        action="release_water",
        affected_nodes=["garden-001"],
        lagrangian_delta=0.5,
        proposed_by="agent-001",
    )
    witness = key.sign(proposal)

    # Tamper
    proposal.lagrangian_delta = 999.0

    vk = _make_verify_key(key)
    ok, reason = verify_witness(proposal, witness, vk)
    assert not ok
    assert "invalid_signature" in reason


def test_canonical_bytes_deterministic():
    """Same proposal should produce identical bytes."""
    p1 = Proposal(
        action="harvest_crop",
        affected_nodes=["b", "a"],
        lagrangian_delta=1.234,
        proposed_by="agent",
        timestamp=1000.0,
    )
    p2 = Proposal(
        action="harvest_crop",
        affected_nodes=["a", "b"],
        lagrangian_delta=1.234,
        proposed_by="agent",
        timestamp=1000.0,
    )
    # affected_nodes are sorted in canonical_bytes
    assert p1.canonical_bytes() == p2.canonical_bytes()


def test_all_actions_have_roles():
    """Every action in the map resolves to a valid Role."""
    for action, role in ACTION_ROLE_MAP.items():
        assert isinstance(role, Role)
