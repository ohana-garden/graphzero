"""
Tests for transport/reticulum_mesh.py

Tests the msgpack codec, config generation, and MeshNode construction
without requiring a live Reticulum network.
"""

import tempfile
from pathlib import Path

import msgpack

from transport.reticulum_mesh import (
    InterfaceMode,
    INTERFACE_CONFIG,
    MeshNode,
    PeerRegistry,
    decode_state_vector,
    encode_state_vector,
    generate_rns_config,
)


# -- codec tests -----------------------------------------------------------

def test_encode_decode_roundtrip():
    """A state-vector survives an encode/decode roundtrip."""
    sv = {
        "node_id": "garden-001",
        "soil_moisture": 0.42,
        "energy_w": 38.7,
        "ts": 1700000000.0,
    }
    raw = encode_state_vector(sv)
    assert isinstance(raw, bytes)
    assert len(raw) < 200

    result = decode_state_vector(raw)
    assert result == sv


def test_decode_corrupt_returns_none():
    """Corrupt bytes return None, no exception raised."""
    assert decode_state_vector(b"\xff\xfe\xfd") is None


def test_decode_non_dict_returns_none():
    """A valid msgpack payload that isn't a dict returns None."""
    raw = msgpack.packb([1, 2, 3])
    assert decode_state_vector(raw) is None


def test_state_vector_compactness():
    """Typical sensor state-vector is under 100 bytes."""
    sv = {
        "n": "g001",
        "sm": 0.42,
        "e": 38.7,
        "t": 1700000000,
    }
    raw = encode_state_vector(sv)
    assert len(raw) < 100, f"Payload {len(raw)} bytes, must be <100"


# -- interface config tests ------------------------------------------------

def test_interface_config_has_all_modes():
    """Every InterfaceMode has a config entry."""
    for mode in InterfaceMode:
        assert mode in INTERFACE_CONFIG
        assert "type" in INTERFACE_CONFIG[mode]


def test_tcp_client_config():
    """TCP client config for Railway simulation."""
    cfg = INTERFACE_CONFIG[InterfaceMode.TCP_CLIENT]
    assert cfg["type"] == "TCPClientInterface"


def test_tcp_server_config():
    """TCP server config."""
    cfg = INTERFACE_CONFIG[InterfaceMode.TCP_SERVER]
    assert cfg["type"] == "TCPServerInterface"


def test_lora_config_has_radio_params():
    """LoRa config must specify frequency, bandwidth, etc."""
    cfg = INTERFACE_CONFIG[InterfaceMode.LORA]
    assert "frequency" in cfg
    assert "bandwidth" in cfg
    assert "spreadingfactor" in cfg


# -- config generation tests -----------------------------------------------

def test_generate_rns_config_tcp_server():
    """Generates a valid Reticulum config file for TCP server."""
    with tempfile.TemporaryDirectory() as td:
        path = generate_rns_config(td, InterfaceMode.TCP_SERVER)
        config_file = Path(path) / "config"
        assert config_file.exists()
        content = config_file.read_text()
        assert "TCPServerInterface" in content
        assert "enable_transport" in content
        assert "listen_port" in content


def test_generate_rns_config_tcp_client():
    """Generates a valid Reticulum config file for TCP client."""
    with tempfile.TemporaryDirectory() as td:
        path = generate_rns_config(td, InterfaceMode.TCP_CLIENT)
        config_file = Path(path) / "config"
        content = config_file.read_text()
        assert "TCPClientInterface" in content
        assert "target_host" in content


def test_generate_rns_config_lora():
    """Generates a valid Reticulum config file for LoRa."""
    with tempfile.TemporaryDirectory() as td:
        path = generate_rns_config(td, InterfaceMode.LORA)
        config_file = Path(path) / "config"
        content = config_file.read_text()
        assert "RNodeInterface" in content
        assert "frequency" in content


def test_generate_rns_config_overrides():
    """Overrides are applied to the generated config."""
    with tempfile.TemporaryDirectory() as td:
        path = generate_rns_config(
            td, InterfaceMode.TCP_CLIENT,
            target_host="10.0.0.1",
            target_port=9999,
        )
        content = (Path(path) / "config").read_text()
        assert "10.0.0.1" in content
        assert "9999" in content


# -- PeerRegistry tests ----------------------------------------------------

def test_peer_registry():
    """PeerRegistry tracks discovered peers."""
    reg = PeerRegistry()
    assert reg.count == 0
    reg.add_peer("abcdef1234", "garden-001")
    assert reg.count == 1
    assert "abcdef1234" in reg.get_peer_hashes()
    reg.update_seen("abcdef1234")
    assert reg.count == 1


# -- MeshNode construction (no RNS needed) ---------------------------------

def test_mesh_node_construction():
    """MeshNode can be instantiated without starting Reticulum."""
    node = MeshNode(node_name="test-garden", on_delivery=lambda sv, h: None)
    assert node.node_name == "test-garden"
    assert node._running is False
    assert node.identity_hash_hex is None
    assert node.delivery_hash_hex is None
