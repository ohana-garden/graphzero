"""
Graph Zero — Reticulum / LXMF Mesh Transport Layer

Real implementation using RNS + LXMF APIs:
    - Generates Reticulum config files per-node
    - Initializes RNS.Reticulum with configdir
    - Creates LXMF.LXMRouter with delivery identity
    - Announces destination for peer discovery
    - Sends/receives msgpack state-vectors via LXMF messages
    - Tracks discovered peers via announce callbacks

TRANSPORT ABSTRACTION:
    The config file generator produces the correct interface block
    for TCP (Railway) or LoRa (physical).  LXMF is transport-blind.
"""

from __future__ import annotations

import os
import threading
import time
from enum import Enum
from pathlib import Path
from typing import Callable

import msgpack
import structlog

log = structlog.get_logger("graph_zero.transport.mesh")


# ---------------------------------------------------------------------------
# Transport interface selector
# ---------------------------------------------------------------------------

class InterfaceMode(Enum):
    TCP_SERVER = "tcp_server"
    TCP_CLIENT = "tcp_client"
    LORA = "lora"


INTERFACE_CONFIG = {
    InterfaceMode.TCP_SERVER: {
        "type": "TCPServerInterface",
        "listen_ip": "0.0.0.0",
        "listen_port": 4242,
    },
    InterfaceMode.TCP_CLIENT: {
        "type": "TCPClientInterface",
        "target_host": "127.0.0.1",
        "target_port": 4242,
    },
    InterfaceMode.LORA: {
        "type": "RNodeInterface",
        "port": "/dev/ttyUSB0",
        "frequency": 915000000,
        "bandwidth": 125000,
        "txpower": 17,
        "spreadingfactor": 8,
    },
}


# ---------------------------------------------------------------------------
# Reticulum config file generator
# ---------------------------------------------------------------------------

def generate_rns_config(
    config_dir: str,
    mode: InterfaceMode,
    interface_name: str = "Graph Zero Link",
    **overrides,
) -> str:
    """Generate a Reticulum config file. Returns config directory path."""
    cfg = dict(INTERFACE_CONFIG[mode])
    cfg.update(overrides)

    config_path = Path(config_dir)
    config_path.mkdir(parents=True, exist_ok=True)

    iface_block = f"  [[{interface_name}]]\n"
    iface_block += f"    type = {cfg['type']}\n"
    iface_block += "    enabled = yes\n"

    if cfg["type"] == "TCPServerInterface":
        iface_block += f"    listen_ip = {cfg.get('listen_ip', '0.0.0.0')}\n"
        iface_block += f"    listen_port = {cfg.get('listen_port', 4242)}\n"
    elif cfg["type"] == "TCPClientInterface":
        iface_block += f"    target_host = {cfg.get('target_host', '127.0.0.1')}\n"
        iface_block += f"    target_port = {cfg.get('target_port', 4242)}\n"
    elif cfg["type"] == "RNodeInterface":
        iface_block += f"    port = {cfg.get('port', '/dev/ttyUSB0')}\n"
        iface_block += f"    frequency = {cfg.get('frequency', 915000000)}\n"
        iface_block += f"    bandwidth = {cfg.get('bandwidth', 125000)}\n"
        iface_block += f"    txpower = {cfg.get('txpower', 17)}\n"
        iface_block += f"    spreadingfactor = {cfg.get('spreadingfactor', 8)}\n"

    config_content = f"""# Graph Zero auto-generated Reticulum config
[reticulum]
  enable_transport = True
  share_instance = Yes

[interfaces]
{iface_block}
"""
    (config_path / "config").write_text(config_content)
    log.info("rns_config_generated", path=str(config_path), mode=mode.value)
    return str(config_path)


# ---------------------------------------------------------------------------
# State-vector codec (msgpack, sub-100 bytes target)
# ---------------------------------------------------------------------------

def encode_state_vector(sv: dict) -> bytes:
    payload = msgpack.packb(sv, use_bin_type=True)
    if len(payload) > 200:
        log.warning("state_vector_oversized", size=len(payload))
    return payload


def decode_state_vector(raw: bytes) -> dict | None:
    try:
        sv = msgpack.unpackb(raw, raw=False)
        if not isinstance(sv, dict):
            log.error("state_vector_not_dict", type=type(sv).__name__)
            return None
        return sv
    except Exception:
        log.error("state_vector_decode_failed", exc_info=True)
        return None


# ---------------------------------------------------------------------------
# Peer registry
# ---------------------------------------------------------------------------

class PeerRegistry:
    """Thread-safe registry of discovered LXMF peers."""

    def __init__(self):
        self._peers: dict[str, dict] = {}
        self._lock = threading.Lock()

    def add_peer(self, dest_hash_hex: str, display_name: str = "") -> None:
        with self._lock:
            self._peers[dest_hash_hex] = {
                "display_name": display_name,
                "discovered_at": time.time(),
                "last_seen": time.time(),
            }
        log.info("peer_discovered", dest=dest_hash_hex[:16], name=display_name)

    def update_seen(self, dest_hash_hex: str) -> None:
        with self._lock:
            if dest_hash_hex in self._peers:
                self._peers[dest_hash_hex]["last_seen"] = time.time()

    def get_peer_hashes(self) -> list[str]:
        with self._lock:
            return list(self._peers.keys())

    @property
    def count(self) -> int:
        return len(self._peers)


# ---------------------------------------------------------------------------
# LXMF Mesh Node
# ---------------------------------------------------------------------------

class MeshNode:
    """
    Real Reticulum + LXMF mesh node with:
        - Config file generation for TCP or LoRa
        - Identity persistence
        - LXMF delivery + announcement
        - Peer discovery
        - State-vector send/receive
    """

    def __init__(
        self,
        node_name: str,
        on_delivery: Callable[[dict, bytes], None] | None = None,
        interface_mode: InterfaceMode = InterfaceMode.TCP_CLIENT,
        config_dir: str | None = None,
        announce_interval: float = 60.0,
        compression_pipeline=None,
        **interface_overrides,
    ):
        self.node_name = node_name
        self._on_delivery = on_delivery
        self._mode = interface_mode
        self._config_dir = config_dir or f"data/rns_{node_name}"
        self._announce_interval = announce_interval
        self._interface_overrides = interface_overrides
        self._compression = compression_pipeline  # Optional NPU pipeline
        self._reticulum = None
        self._identity = None
        self._lxmf_router = None
        self._delivery_dest = None
        self._peers = PeerRegistry()
        self._running = False
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        try:
            import RNS
            import LXMF
        except ImportError:
            log.critical("rns_import_failed", hint="pip install rns lxmf")
            raise

        log.info("mesh_starting", node=self.node_name, mode=self._mode.value)

        try:
            # Generate config and init Reticulum
            config_path = generate_rns_config(
                self._config_dir, self._mode,
                interface_name=f"GZ {self.node_name}",
                **self._interface_overrides,
            )
            self._reticulum = RNS.Reticulum(configdir=config_path)

            # Create or load identity
            id_path = Path(self._config_dir) / "identity"
            id_path.parent.mkdir(parents=True, exist_ok=True)
            if id_path.exists():
                self._identity = RNS.Identity(create_keys=False)
                if not self._identity.load(str(id_path)):
                    self._identity = RNS.Identity(create_keys=True)
            else:
                self._identity = RNS.Identity(create_keys=True)
            self._identity.save(str(id_path))

            # Init LXMF router
            lxmf_storage = os.path.join(self._config_dir, "lxmf")
            os.makedirs(lxmf_storage, exist_ok=True)
            self._lxmf_router = LXMF.LXMRouter(
                identity=self._identity,
                storagepath=lxmf_storage,
            )

            # Register delivery
            self._delivery_dest = self._lxmf_router.register_delivery_identity(
                self._identity, display_name=self.node_name,
            )
            self._lxmf_router.register_delivery_callback(self._handle_delivery)

            # Announce
            if self._delivery_dest:
                self._delivery_dest.announce(
                    app_data=self._lxmf_router.get_announce_app_data(self._delivery_dest.hash)
                )

            # Register announce handler for discovery
            RNS.Transport.register_announce_handler(self._handle_announce)

            self._running = True
            self._thread = threading.Thread(
                target=self._keepalive_loop, name=f"mesh-{self.node_name}", daemon=True,
            )
            self._thread.start()

            log.info(
                "mesh_started", node=self.node_name,
                dest_hash=self._delivery_dest.hexhash if self._delivery_dest else "?",
            )
        except Exception:
            log.critical("mesh_start_failed", node=self.node_name, exc_info=True)
            self._running = False
            raise

    def stop(self) -> None:
        log.info("mesh_stopping", node=self.node_name)
        self._running = False
        if self._thread:
            self._thread.join(timeout=5)

    def _handle_delivery(self, message) -> None:
        try:
            source_hash = getattr(message, "source_hash", b"")
            content = getattr(message, "content", b"")

            log.info("lxmf_received", node=self.node_name,
                     source=source_hash.hex() if source_hash else "?",
                     size=len(content) if content else 0)

            if not content:
                return

            raw = content if isinstance(content, bytes) else content.encode("utf-8")
            if self._compression:
                sv = self._compression.decompress(raw)
                if not sv:
                    sv = decode_state_vector(raw)  # fallback
            else:
                sv = decode_state_vector(raw)
            if sv is None:
                return

            if source_hash:
                self._peers.update_seen(source_hash.hex())

            if self._on_delivery:
                self._on_delivery(sv, source_hash)
        except Exception:
            log.error("delivery_error", node=self.node_name, exc_info=True)

    def _handle_announce(self, destination_hash, announced_identity, app_data) -> None:
        try:
            import RNS
            dest_hex = RNS.hexrep(destination_hash, delimit=False)
            name = ""
            if app_data:
                try:
                    name = app_data.decode("utf-8")
                except Exception:
                    pass
            self._peers.add_peer(dest_hex, name)
        except Exception:
            log.error("announce_error", exc_info=True)

    def send_state_vector(self, dest_hash_hex: str, sv: dict) -> bool:
        try:
            import RNS
            import LXMF

            if not self._lxmf_router or not self._delivery_dest:
                return False

            dest_hash = bytes.fromhex(dest_hash_hex)
            dest_identity = RNS.Identity.recall(dest_hash)
            if dest_identity is None:
                RNS.Transport.request_path(dest_hash)
                time.sleep(0.5)
                dest_identity = RNS.Identity.recall(dest_hash)
                if dest_identity is None:
                    log.warning("dest_unknown", dest=dest_hash_hex[:16])
                    return False

            dest = RNS.Destination(
                dest_identity, RNS.Destination.OUT,
                RNS.Destination.SINGLE, "lxmf", "delivery",
            )
            if self._compression:
                node_id = sv.get("n", sv.get("node_id", self.node_name))
                payload = self._compression.compress(sv, node_id=node_id)
            else:
                payload = encode_state_vector(sv)
            lxm = LXMF.LXMessage(dest, self._delivery_dest, payload,
                                  desired_method=LXMF.LXMessage.DIRECT)
            self._lxmf_router.handle_outbound(lxm)

            log.info("sv_sent", node=self.node_name, dest=dest_hash_hex[:16], size=len(payload))
            return True
        except Exception:
            log.error("sv_send_failed", node=self.node_name, exc_info=True)
            return False

    def broadcast_state_vector(self, sv: dict) -> int:
        sent = 0
        for peer_hash in self._peers.get_peer_hashes():
            if self.send_state_vector(peer_hash, sv):
                sent += 1
        return sent

    def _keepalive_loop(self) -> None:
        last_announce = 0.0
        cycle = 0
        while self._running:
            time.sleep(5)
            cycle += 1
            now = time.time()
            if now - last_announce >= self._announce_interval:
                if self._delivery_dest and self._lxmf_router:
                    try:
                        self._delivery_dest.announce(
                            app_data=self._lxmf_router.get_announce_app_data(self._delivery_dest.hash)
                        )
                    except Exception:
                        log.error("reannounce_failed", exc_info=True)
                last_announce = now
            if cycle % 12 == 0:
                log.debug("mesh_heartbeat", node=self.node_name, peers=self._peers.count)

    @property
    def identity_hash_hex(self) -> str | None:
        return self._identity.hexhash if self._identity else None

    @property
    def delivery_hash_hex(self) -> str | None:
        return self._delivery_dest.hexhash if self._delivery_dest else None

    @property
    def peers(self) -> PeerRegistry:
        return self._peers
