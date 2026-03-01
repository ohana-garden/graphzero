"""Tests for Kuleana crisis escalation protocol."""

from core.kuleana import (
    ESCALATION_CHAIN,
    EscalationLevel,
    EscalationManager,
    Role,
)


def test_escalation_mild_strain():
    """Mild strain opens at lowest escalation level."""
    mgr = EscalationManager()
    esc = mgr.evaluate("c1", "boat-001", "low_power", current_L=-0.8)
    assert esc.current_level == 0
    assert esc.current_role == Role.MAHIAI
    assert mgr.active_count == 1


def test_escalation_severe_strain():
    """Severe strain opens at higher escalation level (KONOHIKI or above)."""
    mgr = EscalationManager()
    esc = mgr.evaluate("c2", "garden-001", "drought", current_L=-4.0)
    assert esc.current_level >= 2
    assert esc.current_role in (Role.KONOHIKI, Role.KAHUNA, Role.ALII)


def test_escalation_critical():
    """Critical strain goes straight to ALII."""
    mgr = EscalationManager()
    esc = mgr.evaluate("c3", "harbor-001", "tsunami", current_L=-12.0)
    assert esc.current_role == Role.ALII


def test_escalation_progressive():
    """Crisis escalates progressively as L worsens."""
    mgr = EscalationManager()
    esc = mgr.evaluate("c4", "boat-001", "engine_failure", current_L=-0.6)
    level_1 = esc.current_level

    # L worsens — should escalate
    esc = mgr.evaluate("c4", "boat-001", "engine_failure", current_L=-3.5)
    assert esc.current_level > level_1


def test_escalation_no_downgrade():
    """Once escalated, a crisis should NOT downgrade even if L improves."""
    mgr = EscalationManager()
    mgr.evaluate("c5", "boat-001", "leak", current_L=-4.0)
    esc_after = mgr.evaluate("c5", "boat-001", "leak", current_L=-0.3)
    # Level should NOT decrease
    assert esc_after.current_level >= 2


def test_resolve_crisis():
    """Resolving a crisis moves it from active to history."""
    mgr = EscalationManager()
    mgr.evaluate("c6", "garden-001", "pest", current_L=-1.0)
    assert mgr.active_count == 1

    resolved = mgr.resolve("c6", witness_id="konohiki-001")
    assert resolved is not None
    assert resolved.resolved is True
    assert resolved.witness_ids == ["konohiki-001"]
    assert mgr.active_count == 0
    assert len(mgr.get_history()) == 1


def test_resolve_nonexistent():
    """Resolving a non-existent crisis returns None."""
    mgr = EscalationManager()
    assert mgr.resolve("bogus") is None


def test_escalation_chain_order():
    """The escalation chain goes from least to most authority."""
    assert ESCALATION_CHAIN[0] == Role.MAHIAI
    assert ESCALATION_CHAIN[-1] == Role.ALII


def test_is_max_escalation():
    esc = EscalationLevel(
        crisis_id="x",
        crisis_node="n",
        crisis_type="t",
        current_level=len(ESCALATION_CHAIN) - 1,
    )
    assert esc.is_max_escalation
