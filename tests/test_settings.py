"""Tests for config/settings.py"""

from config.settings import (
    FalkorConfig,
    MeshConfig,
    NodeIdentity,
    NodeRole,
    InterfaceMode,
    PhysicsConfig,
    Settings,
    load_settings,
)


def test_default_settings():
    s = load_settings()
    assert s.node.node_id == "node-001"
    assert s.node.node_role == NodeRole.GARDEN
    assert s.falkor.port == 6379
    assert s.mesh.interface_mode == InterfaceMode.TCP_CLIENT


def test_env_override(monkeypatch):
    monkeypatch.setenv("GZ_NODE_ID", "boat-999")
    monkeypatch.setenv("GZ_NODE_ROLE", "boat")
    monkeypatch.setenv("GZ_FALKOR_PORT", "7777")
    s = load_settings()
    assert s.node.node_id == "boat-999"
    assert s.node.node_role == NodeRole.BOAT
    assert s.falkor.port == 7777


def test_physics_defaults():
    p = PhysicsConfig()
    assert p.kinetic_weight == 1.0
    assert p.strain_weight == 1.0
    assert p.proximity_ttl_sec == 300.0


def test_all_node_roles():
    for role in NodeRole:
        assert isinstance(role.value, str)


def test_interface_modes():
    for mode in InterfaceMode:
        assert isinstance(mode.value, str)


def test_falkor_config_no_spill_path():
    """FalkorConfig should NOT have a spill_path (no SQLite)."""
    cfg = FalkorConfig()
    assert not hasattr(cfg, "spill_path")
    assert hasattr(cfg, "spill_max_size")


def test_mesh_config_has_rns_dir():
    cfg = MeshConfig()
    assert hasattr(cfg, "config_dir")
    assert hasattr(cfg, "announce_interval")
