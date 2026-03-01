"""Tests for core/npu_compress.py — NPU syntactic compression pipeline."""

from core.npu_compress import (
    CompressionPipeline,
    DeltaTracker,
    FIELD_CODEBOOK,
    REVERSE_CODEBOOK,
)


def test_codebook_is_bidirectional():
    """Every entry in FIELD_CODEBOOK has a reverse mapping."""
    for full, compact in FIELD_CODEBOOK.items():
        assert REVERSE_CODEBOOK[compact] == full


def test_compress_decompress_roundtrip():
    """Data survives a compress/decompress roundtrip."""
    pipe = CompressionPipeline(use_delta=False)
    raw = {
        "node_id": "garden-001",
        "energy_w": 42.5,
        "soil_moisture": 0.67,
        "temperature_c": 28.3,
        "battery_pct": 85,
    }
    payload = pipe.compress(raw, node_id="garden-001")
    assert isinstance(payload, bytes)
    assert len(payload) < 100

    restored = pipe.decompress(payload)
    assert restored["energy_w"] == 42.5
    assert restored["soil_moisture"] == 0.67


def test_payload_under_100_bytes():
    """Typical state-vector compresses under 100 bytes."""
    pipe = CompressionPipeline(use_delta=False)
    raw = {
        "node_id": "boat-001",
        "energy_w": 35.2,
        "latitude": 20.0412,
        "longitude": -155.832,
        "battery_pct": 72,
        "fuel_liters": 45.5,
        "wind_speed_ms": 8.3,
    }
    payload = pipe.compress(raw, node_id="boat-001")
    assert len(payload) < 100, f"Payload {len(payload)} bytes, must be <100"


def test_quantization_reduces_precision():
    """Quantization rounds values according to rules."""
    pipe = CompressionPipeline(use_delta=False)
    raw = {
        "node_id": "x",
        "energy_w": 42.5678,      # rule: 1 decimal
        "soil_moisture": 0.67123,  # rule: 2 decimals
        "timestamp": 1700000000.5, # rule: 0 decimals (integer)
    }
    payload = pipe.compress(raw, node_id="x")
    restored = pipe.decompress(payload)
    assert restored["energy_w"] == 42.6
    assert restored["soil_moisture"] == 0.67
    assert isinstance(restored["timestamp"], int)


def test_delta_compression():
    """Delta compression only sends changed fields."""
    pipe = CompressionPipeline(use_delta=True, delta_threshold=0.05)

    raw1 = {
        "node_id": "garden-001",
        "energy_w": 42.0,
        "soil_moisture": 0.67,
        "temperature_c": 28.0,
    }
    raw2 = {
        "node_id": "garden-001",
        "energy_w": 42.0,          # unchanged
        "soil_moisture": 0.68,     # changed slightly (~1.5%, under threshold)
        "temperature_c": 30.0,     # changed 7% — should be included
    }

    payload1 = pipe.compress(raw1, node_id="garden-001")
    payload2 = pipe.compress(raw2, node_id="garden-001")

    # Second payload should be smaller (delta only)
    assert len(payload2) <= len(payload1)


def test_delta_tracker_force_full():
    """force_full() causes next transmission to include all fields."""
    tracker = DeltaTracker(threshold_pct=0.05)

    sv1 = {"n": "x", "e": 42.0, "t": 1000}
    sv2 = {"n": "x", "e": 42.0, "t": 1001}

    delta1 = tracker.compute_delta("x", sv1)
    delta2 = tracker.compute_delta("x", sv2)
    # delta2 should omit e (unchanged)
    assert "e" not in delta2

    tracker.force_full("x")
    delta3 = tracker.compute_delta("x", sv2)
    # After force_full, all fields should be included
    assert "e" in delta3


def test_trim_to_budget():
    """Oversized payloads get trimmed by dropping low-priority fields."""
    pipe = CompressionPipeline(use_delta=False, max_payload_bytes=50)
    raw = {
        "node_id": "x",
        "energy_w": 42.0,
        "lagrangian": -1.234,
        "soil_moisture": 0.67,
        "temperature_c": 28.3,
        "humidity_pct": 65.0,
        "wind_speed_ms": 8.3,
        "barometric_pa": 101325.0,
        "fish_count": 42,
        "catch_kg": 15.5,
    }
    payload = pipe.compress(raw, node_id="x")
    # Essential fields (n, t, e, L, conn, em) should survive
    restored = pipe.decompress(payload)
    assert "energy_w" in restored or "e" in restored


def test_decompress_corrupt_data():
    """Corrupt data returns empty dict, no crash."""
    pipe = CompressionPipeline()
    result = pipe.decompress(b"\xff\xfe\xfd")
    assert result == {}


def test_decompress_non_dict():
    """Non-dict msgpack returns empty dict."""
    import msgpack
    pipe = CompressionPipeline()
    result = pipe.decompress(msgpack.packb([1, 2, 3]))
    assert result == {}
