"""Tests for core/inventory.py — Resource inventory model."""

from core.inventory import (
    Inventory,
    ResourceSlot,
    create_boat_inventory,
    create_garden_inventory,
    create_harbor_inventory,
    create_inventory_for_role,
    create_truck_inventory,
)


def test_register_and_get():
    inv = Inventory("test-node")
    inv.register("kalo", initial_qty=50.0, capacity=200.0, unit="kg")
    assert inv.get("kalo") == 50.0
    assert inv.get("nonexistent") == 0.0


def test_deposit():
    inv = Inventory("test-node")
    inv.register("wai", initial_qty=10.0, capacity=100.0)
    actual = inv.deposit("wai", 30.0)
    assert actual == 30.0
    assert inv.get("wai") == 40.0


def test_deposit_at_capacity():
    inv = Inventory("test-node")
    inv.register("fuel", initial_qty=90.0, capacity=100.0)
    actual = inv.deposit("fuel", 50.0)
    assert actual == 10.0  # only 10 units of space
    assert inv.get("fuel") == 100.0


def test_withdraw():
    inv = Inventory("test-node")
    inv.register("ia", initial_qty=50.0)
    actual = inv.withdraw("ia", 20.0)
    assert actual == 20.0
    assert inv.get("ia") == 30.0


def test_withdraw_insufficient():
    inv = Inventory("test-node")
    inv.register("ia", initial_qty=10.0)
    actual = inv.withdraw("ia", 50.0)
    assert actual == 10.0  # can only withdraw what's available
    assert inv.get("ia") == 0.0


def test_has_sufficient():
    inv = Inventory("test-node")
    inv.register("kalo", initial_qty=50.0)
    assert inv.has_sufficient("kalo", 30.0)
    assert not inv.has_sufficient("kalo", 60.0)


def test_to_dict():
    inv = Inventory("test-node")
    inv.register("kalo", initial_qty=100.0, capacity=500.0, unit="kg")
    d = inv.to_dict()
    assert "kalo" in d
    assert d["kalo"]["qty"] == 100.0
    assert d["kalo"]["unit"] == "kg"
    assert d["kalo"]["fill"] == 20.0


def test_to_compact_dict():
    inv = Inventory("test-node")
    inv.register("kalo", initial_qty=50.0)
    inv.register("wai", initial_qty=0.0)
    compact = inv.to_compact_dict()
    assert "kalo" in compact
    assert "wai" not in compact  # zero qty excluded


def test_resource_names():
    inv = Inventory("test-node")
    inv.register("kalo")
    inv.register("wai")
    assert set(inv.resource_names) == {"kalo", "wai"}


def test_change_log():
    inv = Inventory("test-node")
    inv.register("kalo", initial_qty=50.0)
    inv.deposit("kalo", 10.0)
    inv.withdraw("kalo", 5.0)
    log = inv.get_change_log()
    assert len(log) == 2
    assert log[0]["action"] == "deposit"
    assert log[1]["action"] == "withdraw"


def test_auto_register_on_deposit():
    inv = Inventory("test-node")
    inv.deposit("mystery", 25.0)
    assert inv.get("mystery") == 25.0


def test_garden_inventory():
    inv = create_garden_inventory("garden-001")
    assert inv.get("kalo") == 100.0
    assert inv.get("wai") == 200.0
    assert inv.get("solar_w") == 80.0


def test_harbor_inventory():
    inv = create_harbor_inventory("harbor-001")
    assert inv.get("ia") == 50.0
    assert inv.get("fuel") == 100.0


def test_boat_inventory():
    inv = create_boat_inventory("boat-001")
    assert inv.get("ia") == 20.0
    assert inv.get("fuel") == 80.0


def test_truck_inventory():
    inv = create_truck_inventory("tacoma-001")
    assert inv.get("cargo") == 0.0
    assert inv.get("fuel") == 150.0


def test_create_for_role():
    inv = create_inventory_for_role("g1", "garden")
    assert inv.get("kalo") > 0
    inv2 = create_inventory_for_role("x1", "unknown_role")
    assert inv2.total_resources == 0.0


def test_fill_pct():
    slot = ResourceSlot(resource="x", quantity=50.0, capacity=200.0)
    assert slot.fill_pct == 25.0


def test_harvest_cap():
    inv = Inventory("test")
    inv.register("kalo", harvest_cap=30.0)
    assert inv.get_harvest_cap("kalo") == 30.0
    assert inv.get_harvest_cap("nonexistent") == 0.0
