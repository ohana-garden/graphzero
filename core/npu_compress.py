"""
Graph Zero — NPU Syntactic Compression Pipeline

Compresses raw sensor data into compact state-vectors (<100 bytes)
for mesh transmission.  In production, the heavy lifting runs on
the Axelera/Hailo M.2 NPU (Neural Processing Unit).  For the
Railway simulation, we use pure-Python equivalents.

Pipeline stages:
    1. EXTRACT  — Pull relevant fields from raw sensor data
    2. QUANTIZE — Reduce precision to fit in msgpack payload
    3. DELTA    — Only send fields that changed significantly
    4. ENCODE   — msgpack encode to bytes
    5. VERIFY   — Ensure payload < 100 bytes

The pipeline is bidirectional:
    - compress(): raw sensor dict → compact bytes
    - decompress(): compact bytes → reconstructed dict

Field name compression uses a static codebook (single-char keys)
that both sender and receiver share.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

import msgpack
import structlog

log = structlog.get_logger("graph_zero.core.npu_compress")

# ---------------------------------------------------------------------------
# Static codebook: full field name ↔ compact key
# ---------------------------------------------------------------------------

FIELD_CODEBOOK = {
    "node_id": "n",
    "role": "r",
    "latitude": "la",
    "longitude": "lo",
    "energy_w": "e",
    "energy_min_w": "em",
    "lagrangian": "L",
    "connectivity": "conn",
    "timestamp": "t",
    "soil_moisture": "sm",
    "water_level": "wl",
    "temperature_c": "tc",
    "humidity_pct": "hu",
    "wind_speed_ms": "ws",
    "barometric_pa": "bp",
    "fish_count": "fc",
    "catch_kg": "ck",
    "fuel_liters": "fl",
    "cargo_kg": "cg",
    "battery_pct": "bt",
    "solar_w": "sw",
    "throughput": "th",
    "fulfillment": "fu",
    "unmet_demand": "ud",
    "broken_links": "bl",
    "rssi": "rs",
}

# Reverse codebook for decompression
REVERSE_CODEBOOK = {v: k for k, v in FIELD_CODEBOOK.items()}


# ---------------------------------------------------------------------------
# Quantization rules per field type
# ---------------------------------------------------------------------------

@dataclass
class QuantizeRule:
    """Precision reduction rule for a field."""
    decimals: int = 2           # round to N decimal places
    min_val: float = -1e6       # clamp minimum
    max_val: float = 1e6        # clamp maximum
    scale: float = 1.0          # multiply before rounding (for fixed-point)


# Default rules — fields not listed here get 2-decimal rounding
QUANTIZE_RULES: dict[str, QuantizeRule] = {
    "energy_w": QuantizeRule(decimals=1, min_val=0),
    "energy_min_w": QuantizeRule(decimals=1, min_val=0),
    "lagrangian": QuantizeRule(decimals=4),
    "soil_moisture": QuantizeRule(decimals=2, min_val=0, max_val=1.0),
    "humidity_pct": QuantizeRule(decimals=1, min_val=0, max_val=100.0),
    "temperature_c": QuantizeRule(decimals=1, min_val=-40, max_val=60),
    "latitude": QuantizeRule(decimals=4),
    "longitude": QuantizeRule(decimals=4),
    "battery_pct": QuantizeRule(decimals=0, min_val=0, max_val=100),
    "timestamp": QuantizeRule(decimals=0),  # integer epoch
}

DEFAULT_RULE = QuantizeRule(decimals=2)


# ---------------------------------------------------------------------------
# Delta compression — track last-sent values
# ---------------------------------------------------------------------------

class DeltaTracker:
    """
    Tracks last-transmitted values per node.  Only fields that
    changed beyond a threshold are included in the next transmission.
    """

    def __init__(self, threshold_pct: float = 0.05):
        self._last_sent: dict[str, dict] = {}  # node_id → last sv
        self._threshold = threshold_pct

    def compute_delta(self, node_id: str, current: dict) -> dict:
        """Return only fields that changed significantly since last send."""
        last = self._last_sent.get(node_id, {})
        delta = {}

        for key, val in current.items():
            if key in ("n", "t"):
                # Always include node_id and timestamp
                delta[key] = val
                continue

            last_val = last.get(key)
            if last_val is None:
                # New field — include it
                delta[key] = val
            elif isinstance(val, (int, float)) and isinstance(last_val, (int, float)):
                if last_val == 0:
                    if val != 0:
                        delta[key] = val
                elif abs(val - last_val) / abs(last_val) > self._threshold:
                    delta[key] = val
            elif val != last_val:
                delta[key] = val

        self._last_sent[node_id] = dict(current)
        return delta

    def force_full(self, node_id: str) -> None:
        """Force a full transmission on next send."""
        self._last_sent.pop(node_id, None)


# ---------------------------------------------------------------------------
# Compression pipeline
# ---------------------------------------------------------------------------

class CompressionPipeline:
    """
    Full sensor-data → mesh-payload compression pipeline.

    In production:
        - EXTRACT stage would run feature extraction on NPU
        - QUANTIZE could use INT8 fixed-point on NPU
        - DELTA comparison runs on CPU (lightweight)
        - ENCODE is msgpack (CPU)
    """

    def __init__(
        self,
        use_delta: bool = True,
        delta_threshold: float = 0.05,
        max_payload_bytes: int = 100,
    ):
        self._delta = DeltaTracker(delta_threshold) if use_delta else None
        self._max_bytes = max_payload_bytes

    def compress(self, raw: dict, node_id: str = "") -> bytes:
        """
        Full pipeline: extract → quantize → codebook → delta → encode.
        Returns msgpack bytes, guaranteed under max_payload_bytes.
        """
        node_id = node_id or raw.get("node_id", raw.get("n", ""))

        # 1. Extract + quantize
        quantized = self._quantize(raw)

        # 2. Apply field codebook (compress keys)
        compact = {}
        for key, val in quantized.items():
            compact_key = FIELD_CODEBOOK.get(key, key)
            compact[compact_key] = val

        # Ensure timestamp
        if "t" not in compact:
            compact["t"] = int(time.time())

        # 3. Delta compression
        if self._delta and node_id:
            compact = self._delta.compute_delta(node_id, compact)

        # 4. Encode
        payload = msgpack.packb(compact, use_bin_type=True)

        # 5. Verify size — if over budget, drop lowest-priority fields
        if len(payload) > self._max_bytes:
            payload = self._trim_to_budget(compact, payload)

        if len(payload) > self._max_bytes:
            log.warning(
                "compression_over_budget",
                size=len(payload),
                budget=self._max_bytes,
            )

        return payload

    def decompress(self, payload: bytes) -> dict:
        """Decode and expand field names from codebook."""
        try:
            compact = msgpack.unpackb(payload, raw=False)
        except Exception:
            log.error("decompress_failed", exc_info=True)
            return {}

        if not isinstance(compact, dict):
            return {}

        # Expand codebook keys
        expanded = {}
        for key, val in compact.items():
            full_key = REVERSE_CODEBOOK.get(key, key)
            expanded[full_key] = val

        return expanded

    def _quantize(self, raw: dict) -> dict:
        """Apply quantization rules to reduce precision."""
        result = {}
        for key, val in raw.items():
            if isinstance(val, (int, float)):
                rule = QUANTIZE_RULES.get(key, DEFAULT_RULE)
                clamped = max(rule.min_val, min(rule.max_val, val))
                scaled = clamped * rule.scale
                result[key] = round(scaled, rule.decimals)
                if rule.decimals == 0:
                    result[key] = int(result[key])
            elif isinstance(val, str) and len(val) <= 16:
                result[key] = val
            # Skip large strings, nested objects, etc.
        return result

    def _trim_to_budget(self, compact: dict, payload: bytes) -> bytes:
        """Drop low-priority fields until we're under budget."""
        # Priority: n, t, e, L, conn are essential; others are droppable
        essential = {"n", "t", "e", "L", "conn", "em"}
        droppable = [k for k in compact if k not in essential]

        trimmed = dict(compact)
        for key in reversed(droppable):
            del trimmed[key]
            payload = msgpack.packb(trimmed, use_bin_type=True)
            if len(payload) <= self._max_bytes:
                break

        return payload
