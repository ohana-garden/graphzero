"""
Graph Zero — Temporal Ledger (Graphiti on FalkorDB)

The temporal graph is the immutable historical record of all
state transitions, resource flows, and witnessed actions in the
Ahupua'a.  Named after "Hana" — work/energy in Hawaiian.

ARCHITECTURE:
    PRIMARY: Graphiti temporal graph backed by FalkorDB
        - Episodic memory with temporal NEXT_EPISODE chains
        - Entity extraction for nodes/resources/actions
        - Temporal queries via Graphiti search API
    RESILIENCE: In-memory bounded deque
        - If FalkorDB is down, entries queue in memory
        - Drain cycle replays them when FalkorDB reconnects
        - NO SQLITE. Memory only.

The LedgerEntry dataclass is the universal record format.
Callers use append() and query methods — they don't care
whether Graphiti or the memory queue handles it.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone

import structlog

log = structlog.get_logger("graph_zero.core.temporal_ledger")

GENESIS_HASH = "0" * 64


# ---------------------------------------------------------------------------
# Ledger entry
# ---------------------------------------------------------------------------

@dataclass
class LedgerEntry:
    entry_type: str            # "transfer", "harvest", "witness", "state_change"
    source_node: str
    action: str
    target_node: str = ""
    resource: str = ""
    quantity: float = 0.0
    hana_cost: float = 0.0
    lagrangian: float = 0.0
    witness_id: str = ""
    payload: dict = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)
    entry_hash: str = ""
    prev_hash: str = ""
    seq: int = 0
    graphiti_episode_id: str = ""


def _compute_hash(prev_hash: str, entry: LedgerEntry) -> str:
    blob = (
        f"{prev_hash}|{entry.timestamp}|{entry.entry_type}|"
        f"{entry.source_node}|{entry.target_node}|{entry.action}|"
        f"{entry.resource}|{entry.quantity}|{entry.hana_cost}|"
        f"{entry.lagrangian}|{entry.witness_id}|"
        f"{json.dumps(entry.payload, sort_keys=True)}"
    )
    return hashlib.sha256(blob.encode()).hexdigest()


# ---------------------------------------------------------------------------
# In-memory entry buffer (resilience layer, no SQLite)
# ---------------------------------------------------------------------------

class EntryBuffer:
    """
    Thread-safe bounded in-memory buffer for ledger entries.
    Keeps the last N entries for local queries even when
    Graphiti is offline.
    """

    def __init__(self, max_size: int = 50000):
        self._entries: deque[LedgerEntry] = deque(maxlen=max_size)
        self._unsynced: deque[LedgerEntry] = deque(maxlen=max_size)
        self._lock = threading.Lock()
        self._seq_counter = 0
        self._last_hash = GENESIS_HASH

    def append(self, entry: LedgerEntry, synced: bool = False) -> LedgerEntry:
        with self._lock:
            self._seq_counter += 1
            entry.seq = self._seq_counter
            entry.prev_hash = self._last_hash
            entry.entry_hash = _compute_hash(self._last_hash, entry)
            self._last_hash = entry.entry_hash
            self._entries.append(entry)
            if not synced:
                self._unsynced.append(entry)
        return entry

    def pop_unsynced(self, batch_size: int = 50) -> list[LedgerEntry]:
        with self._lock:
            batch = []
            for _ in range(min(batch_size, len(self._unsynced))):
                batch.append(self._unsynced.popleft())
            return batch

    def requeue_unsynced(self, entries: list[LedgerEntry]) -> None:
        with self._lock:
            for e in reversed(entries):
                self._unsynced.appendleft(e)

    @property
    def unsynced_count(self) -> int:
        return len(self._unsynced)

    def query_by_node(self, node_id: str, limit: int = 100) -> list[LedgerEntry]:
        with self._lock:
            results = [
                e for e in self._entries
                if e.source_node == node_id or e.target_node == node_id
            ]
            return list(reversed(results[-limit:]))

    def query_by_type(self, entry_type: str, limit: int = 100) -> list[LedgerEntry]:
        with self._lock:
            results = [e for e in self._entries if e.entry_type == entry_type]
            return list(reversed(results[-limit:]))

    def tail(self, n: int = 20) -> list[LedgerEntry]:
        with self._lock:
            entries = list(self._entries)
            return entries[-n:]

    def count(self) -> int:
        return len(self._entries)

    def verify_chain(self, limit: int = 0) -> tuple[bool, int, str]:
        with self._lock:
            entries = list(self._entries)
            if limit > 0:
                entries = entries[:limit]
        if not entries:
            return True, 0, ""
        prev = GENESIS_HASH
        for i, entry in enumerate(entries):
            if entry.prev_hash != prev:
                return False, i, f"seq={entry.seq}: prev_hash mismatch"
            expected = _compute_hash(prev, entry)
            if entry.entry_hash != expected:
                return False, i, f"seq={entry.seq}: entry_hash mismatch"
            prev = entry.entry_hash
        return True, len(entries), ""


# ---------------------------------------------------------------------------
# Graphiti temporal graph layer
# ---------------------------------------------------------------------------

class GraphitiLayer:
    """
    Graphiti episodic memory backed by FalkorDB.
    Uses local LLM/embedder clients — fully offline.
    """

    def __init__(
        self,
        falkor_host: str = "127.0.0.1",
        falkor_port: int = 6379,
        group_id: str = "ahupuaa",
    ):
        self._host = falkor_host
        self._port = falkor_port
        self._group_id = group_id
        self._graphiti = None
        self._last_episode_uuid: str | None = None

    def connect(self) -> bool:
        try:
            # Fail-fast connectivity probe.
            # Graphiti's driver can block on network issues; the ledger should
            # remain usable even when FalkorDB is unreachable.
            import socket
            try:
                sock = socket.create_connection((self._host, self._port), timeout=0.2)
                sock.close()
            except OSError:
                self._graphiti = None
                log.info("graphiti_offline", host=self._host, port=self._port)
                return False

            from graphiti_core import Graphiti
            from graphiti_core.driver.falkordb_driver import FalkorDriver
            from core.local_llm import LocalLLMClient, LocalEmbedder, LocalCrossEncoder

            driver = FalkorDriver(
                host=self._host,
                port=self._port,
                database=f"graphiti_{self._group_id}",
            )
            self._graphiti = Graphiti(
                graph_driver=driver,
                llm_client=LocalLLMClient(),
                embedder=LocalEmbedder(),
                cross_encoder=LocalCrossEncoder(),
                store_raw_episode_content=True,
            )

            import asyncio
            try:
                loop = asyncio.get_event_loop()
                if loop.is_closed():
                    loop = asyncio.new_event_loop()
                    asyncio.set_event_loop(loop)
            except RuntimeError:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)

            loop.run_until_complete(self._graphiti.build_indices_and_constraints())
            log.info("graphiti_connected", host=self._host, port=self._port)
            return True
        except Exception:
            self._graphiti = None
            log.warning("graphiti_connect_failed", exc_info=True)
            return False

    @property
    def connected(self) -> bool:
        return self._graphiti is not None

    def add_episode(self, entry: LedgerEntry) -> str | None:
        if not self._graphiti:
            return None
        try:
            import asyncio
            from graphiti_core.nodes import EpisodeType

            episode_body = json.dumps({
                "entry_type": entry.entry_type,
                "source_node": entry.source_node,
                "target_node": entry.target_node,
                "action": entry.action,
                "resource": entry.resource,
                "quantity": entry.quantity,
                "hana_cost": entry.hana_cost,
                "lagrangian": entry.lagrangian,
                "witness_id": entry.witness_id,
                "entry_hash": entry.entry_hash,
                "payload": entry.payload,
            }, sort_keys=True)

            ref_time = datetime.fromtimestamp(entry.timestamp, tz=timezone.utc)
            prev_uuids = [self._last_episode_uuid] if self._last_episode_uuid else []

            loop = asyncio.get_event_loop()
            result = loop.run_until_complete(
                self._graphiti.add_episode(
                    name=f"{entry.entry_type}:{entry.action}",
                    episode_body=episode_body,
                    source_description=f"ahupuaa_node:{entry.source_node}",
                    reference_time=ref_time,
                    source=EpisodeType.json,
                    group_id=self._group_id,
                    previous_episode_uuids=prev_uuids,
                )
            )

            if result and result.episode:
                self._last_episode_uuid = result.episode.uuid
                log.info(
                    "graphiti_episode_added",
                    uuid=result.episode.uuid[:12],
                    type=entry.entry_type,
                )
                return result.episode.uuid
        except Exception:
            log.error("graphiti_episode_failed", exc_info=True)
        return None

    def close(self) -> None:
        if self._graphiti:
            try:
                import asyncio
                loop = asyncio.get_event_loop()
                loop.run_until_complete(self._graphiti.close())
            except Exception:
                pass
            self._graphiti = None


# ---------------------------------------------------------------------------
# TemporalLedger — unified interface
# ---------------------------------------------------------------------------

class TemporalLedger:
    """
    Dual-layer temporal ledger:
        1. Graphiti on FalkorDB (primary — temporal graph)
        2. In-memory buffer (resilience — never die)

    Every entry goes to memory first (instant, always works).
    If Graphiti is up, it's also written there for temporal
    graph queries.  Unsynced entries drain to Graphiti on
    reconnection.
    """

    def __init__(
        self,
        falkor_host: str = "127.0.0.1",
        falkor_port: int = 6379,
        group_id: str = "ahupuaa",
        buffer_size: int = 50000,
    ):
        self._buffer = EntryBuffer(max_size=buffer_size)
        self._graphiti = GraphitiLayer(falkor_host, falkor_port, group_id)
        self._graphiti.connect()

    @property
    def connected(self) -> bool:
        """Always true — memory buffer is always available."""
        return True

    @property
    def graphiti_connected(self) -> bool:
        return self._graphiti.connected

    def append(self, entry: LedgerEntry) -> LedgerEntry | None:
        """Append to memory buffer and optionally to Graphiti."""
        synced = False
        if self._graphiti.connected:
            episode_id = self._graphiti.add_episode(entry)
            if episode_id:
                entry.graphiti_episode_id = episode_id
                synced = True

        result = self._buffer.append(entry, synced=synced)
        log.info(
            "ledger_appended",
            seq=result.seq,
            hash=result.entry_hash[:16],
            graphiti_synced=synced,
        )
        return result

    def drain_to_graphiti(self, batch_size: int = 50) -> int:
        """Replay unsynced entries to Graphiti."""
        if not self._graphiti.connected:
            self._graphiti.connect()
        if not self._graphiti.connected:
            return 0

        batch = self._buffer.pop_unsynced(batch_size)
        replayed = 0
        failed = []
        for entry in batch:
            episode_id = self._graphiti.add_episode(entry)
            if episode_id:
                replayed += 1
            else:
                failed.append(entry)
                failed.extend(batch[batch.index(entry) + 1:])
                break

        if failed:
            self._buffer.requeue_unsynced(failed)
        if replayed:
            log.info("ledger_drain_complete", replayed=replayed)
        return replayed

    def query_by_node(self, node_id: str, limit: int = 100) -> list[LedgerEntry]:
        return self._buffer.query_by_node(node_id, limit)

    def query_by_type(self, entry_type: str, limit: int = 100) -> list[LedgerEntry]:
        return self._buffer.query_by_type(entry_type, limit)

    def tail(self, n: int = 20) -> list[LedgerEntry]:
        return self._buffer.tail(n)

    def count(self) -> int:
        return self._buffer.count()

    def verify_chain(self, limit: int = 0) -> tuple[bool, int, str]:
        return self._buffer.verify_chain(limit)

    def close(self) -> None:
        self._graphiti.close()
