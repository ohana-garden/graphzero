"""Tests for core/kapu.py — Mathematical Kapu boundaries."""

import time

from core.kapu import (
    Kapu,
    KapuCategory,
    KapuRegistry,
)


def test_energy_floor_allows_safe_action():
    reg = KapuRegistry()
    current = {"energy_w": 50.0, "energy_min_w": 10.0}
    proposed = {"energy_delta_w": -20.0}  # 50 - 20 = 30, above floor
    ok, violations = reg.check_all(current, proposed)
    assert ok, f"Should pass: {violations}"


def test_energy_floor_blocks_dangerous_drain():
    reg = KapuRegistry()
    current = {"energy_w": 12.0, "energy_min_w": 10.0}
    proposed = {"energy_delta_w": -5.0}  # 12 - 5 = 7, below floor
    ok, violations = reg.check_all(current, proposed)
    assert not ok
    assert any("energy_below_survival" in v for v in violations)


def test_harvest_cap_respected():
    reg = KapuRegistry()
    current = {"harvest_cap": 10.0}
    proposed = {"harvest_qty": 15.0}
    ok, violations = reg.check_all(current, proposed)
    assert not ok
    assert any("harvest_exceeds_cap" in v for v in violations)


def test_no_abandon_crisis_node():
    reg = KapuRegistry()
    current = {"lagrangian": -1.5}  # node is in crisis
    proposed = {"outflow_qty": 5.0}  # trying to drain it
    ok, violations = reg.check_all(current, proposed)
    assert not ok
    assert any("cannot_drain_crisis_node" in v for v in violations)


def test_stale_data_veto():
    reg = KapuRegistry()
    current = {
        "ts": time.time() - 1000,  # 1000 sec old
        "max_data_age_sec": 600,
    }
    proposed = {}
    ok, violations = reg.check_all(current, proposed)
    assert not ok
    assert any("data_too_stale" in v for v in violations)


def test_fresh_data_passes():
    reg = KapuRegistry()
    current = {
        "ts": time.time(),
        "max_data_age_sec": 600,
        "energy_w": 50.0,       # must satisfy energy floor kapu
        "energy_min_w": 10.0,
    }
    proposed = {}
    ok, violations = reg.check_all(current, proposed)
    assert ok, f"Should pass with fresh data: {violations}"


def test_kapu_cannot_be_removed():
    """Kapu can be added but there is no remove method."""
    reg = KapuRegistry()
    initial_count = len(reg.all_kapu)
    reg.add(Kapu(
        kapu_id="test-kapu",
        name="Test",
        category=KapuCategory.ECOLOGICAL,
        predicate=lambda c, p: (True, "ok"),
    ))
    assert len(reg.all_kapu) == initial_count + 1
    assert not hasattr(reg, "remove")
