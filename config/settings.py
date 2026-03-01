"""
Graph Zero — Central Node Configuration

Single source of truth for all tunables.  Values are read from
environment variables (for Docker/Railway injection) with sane
defaults for local development.

No YAML/TOML parsers — stdlib only.  Zero external dependencies.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from enum import Enum


class NodeRole(Enum):
    """Physical node archetypes in the Ahupua'a topology."""
    GARDEN = "garden"
    HARBOR = "harbor"
    BOAT = "boat"
    TRUCK = "truck"


class InterfaceMode(Enum):
    TCP_SERVER = "tcp_server"
    TCP_CLIENT = "tcp_client"
    LORA = "lora"


def _env(key: str, default: str) -> str:
    return os.environ.get(key, default)


def _env_int(key: str, default: int) -> int:
    return int(os.environ.get(key, str(default)))


def _env_float(key: str, default: float) -> float:
    return float(os.environ.get(key, str(default)))


def _env_bool(key: str, default: bool) -> bool:
    val = os.environ.get(key, str(default)).lower()
    return val in ("true", "1", "yes")


# ---------------------------------------------------------------------------
# Node identity
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class NodeIdentity:
    node_id: str = field(default_factory=lambda: _env("GZ_NODE_ID", "node-001"))
    node_name: str = field(default_factory=lambda: _env("GZ_NODE_NAME", "Local Dev Node"))
    node_role: NodeRole = field(
        default_factory=lambda: NodeRole(_env("GZ_NODE_ROLE", "garden"))
    )
    lat: float = field(default_factory=lambda: _env_float("GZ_LAT", 20.12))
    lon: float = field(default_factory=lambda: _env_float("GZ_LON", -155.59))


# ---------------------------------------------------------------------------
# FalkorDB
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FalkorConfig:
    host: str = field(default_factory=lambda: _env("GZ_FALKOR_HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: _env_int("GZ_FALKOR_PORT", 6379))
    graph_name: str = field(default_factory=lambda: _env("GZ_FALKOR_GRAPH", "ahupuaa"))
    graphiti_group_id: str = field(
        default_factory=lambda: _env("GZ_GRAPHITI_GROUP", "ahupuaa")
    )
    spill_max_size: int = field(
        default_factory=lambda: _env_int("GZ_SPILL_MAX_SIZE", 10000)
    )


# ---------------------------------------------------------------------------
# Reticulum / LXMF mesh transport
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class MeshConfig:
    # Mesh is optional. In production it can be enabled explicitly.
    # Default is False to keep bootstrap deterministic in environments
    # where Reticulum is installed but networking is unavailable.
    enabled: bool = field(default_factory=lambda: _env_bool("GZ_MESH_ENABLED", False))
    interface_mode: InterfaceMode = field(
        default_factory=lambda: InterfaceMode(_env("GZ_MESH_MODE", "tcp_client"))
    )
    tcp_host: str = field(default_factory=lambda: _env("GZ_MESH_TCP_HOST", "127.0.0.1"))
    tcp_port: int = field(default_factory=lambda: _env_int("GZ_MESH_TCP_PORT", 4242))
    lora_device: str = field(default_factory=lambda: _env("GZ_LORA_DEVICE", "/dev/ttyUSB0"))
    lora_freq: int = field(default_factory=lambda: _env_int("GZ_LORA_FREQ", 915000000))
    lora_bw: int = field(default_factory=lambda: _env_int("GZ_LORA_BW", 125000))
    lora_sf: int = field(default_factory=lambda: _env_int("GZ_LORA_SF", 8))
    lora_txpower: int = field(default_factory=lambda: _env_int("GZ_LORA_TXPOWER", 17))
    config_dir: str = field(
        default_factory=lambda: _env("GZ_RNS_CONFIG_DIR", "data/rns")
    )
    announce_interval: float = field(
        default_factory=lambda: _env_float("GZ_ANNOUNCE_INTERVAL", 60.0)
    )


# ---------------------------------------------------------------------------
# Lagrangian physics engine
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PhysicsConfig:
    """Tunables for the Lagrangian fitness function L = K_tau - V."""
    kinetic_weight: float = field(
        default_factory=lambda: _env_float("GZ_KINETIC_WEIGHT", 1.0)
    )
    strain_weight: float = field(
        default_factory=lambda: _env_float("GZ_STRAIN_WEIGHT", 1.0)
    )
    proximity_ttl_sec: float = field(
        default_factory=lambda: _env_float("GZ_PROXIMITY_TTL", 300.0)
    )
    heartbeat_interval_sec: float = field(
        default_factory=lambda: _env_float("GZ_HEARTBEAT_SEC", 60.0)
    )
    spill_drain_interval_sec: float = field(
        default_factory=lambda: _env_float("GZ_SPILL_DRAIN_SEC", 30.0)
    )
    spill_drain_batch: int = field(
        default_factory=lambda: _env_int("GZ_SPILL_DRAIN_BATCH", 50)
    )
    ledger_drain_interval_sec: float = field(
        default_factory=lambda: _env_float("GZ_LEDGER_DRAIN_SEC", 30.0)
    )
    ledger_drain_batch: int = field(
        default_factory=lambda: _env_int("GZ_LEDGER_DRAIN_BATCH", 50)
    )


# ---------------------------------------------------------------------------
# Monitoring
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class MonitorConfig:
    enabled: bool = field(default_factory=lambda: _env_bool("GZ_MONITOR_ENABLED", True))
    host: str = field(default_factory=lambda: _env("GZ_MONITOR_HOST", "0.0.0.0"))
    port: int = field(default_factory=lambda: _env_int("GZ_MONITOR_PORT", 8080))


# ---------------------------------------------------------------------------
# Agent / cognitive layer
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class AgentConfig:
    max_dag_depth: int = field(
        default_factory=lambda: _env_int("GZ_MAX_DAG_DEPTH", 8)
    )
    max_subagents: int = field(
        default_factory=lambda: _env_int("GZ_MAX_SUBAGENTS", 4)
    )
    evolve_mutation_rate: float = field(
        default_factory=lambda: _env_float("GZ_EVOLVE_MUTATION_RATE", 0.05)
    )
    evolve_population_size: int = field(
        default_factory=lambda: _env_int("GZ_EVOLVE_POP_SIZE", 12)
    )
    evolve_generations: int = field(
        default_factory=lambda: _env_int("GZ_EVOLVE_GENS", 10)
    )
    strain_threshold: float = field(
        default_factory=lambda: _env_float("GZ_STRAIN_THRESHOLD", -0.5)
    )


# ---------------------------------------------------------------------------
# Top-level settings singleton
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Settings:
    node: NodeIdentity = field(default_factory=NodeIdentity)
    falkor: FalkorConfig = field(default_factory=FalkorConfig)
    mesh: MeshConfig = field(default_factory=MeshConfig)
    physics: PhysicsConfig = field(default_factory=PhysicsConfig)
    monitor: MonitorConfig = field(default_factory=MonitorConfig)
    agent: AgentConfig = field(default_factory=AgentConfig)


def load_settings() -> Settings:
    """Build a fully-resolved Settings object from the environment."""
    return Settings()
