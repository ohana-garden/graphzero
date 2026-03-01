# CLAUDE.md — Graph Zero Handoff Package

## What Is This Project?

**Graph Zero** is a decentralized, offline-first, autonomous operating system for the Hawaiian archipelago. It replaces centralized cloud infrastructure with a thermodynamic, AI-driven mesh network governed by indigenous Kuleana (responsibility).

## CRITICAL RULES

1. **NO SQLITE. EVER.** — The user has stated this explicitly and with extreme emphasis. All persistence is FalkorDB. All resilience buffers are in-memory bounded `collections.deque`. If you add SQLite anywhere the user will reject it immediately.

2. **NO external API dependencies** — Fully offline-first. No OpenAI, no cloud LLMs. The `LocalLLMClient`, `LocalEmbedder`, and `LocalCrossEncoder` in `core/local_llm.py` provide deterministic local alternatives for Graphiti.

3. **Keep going until done** — The user wants continuous building, not stopping to ask questions. Build, test, iterate.

## Current State (tests in `tests/`, all passing)

```
python -m pytest tests/ -v    # Run all 140 tests
```

### Project Structure

```
graph-zero/
├── config/
│   └── settings.py          — Env-var config with GZ_ prefix
├── core/
│   ├── falkor_schema.py      — FalkorDB spatial graph + in-memory SpillQueue
│   ├── temporal_ledger.py    — Graphiti on FalkorDB + in-memory EntryBuffer
│   ├── local_llm.py          — Offline Graphiti clients (LLM, embedder, cross-encoder)
│   ├── lagrangian.py         — L = K_tau - V fitness function
│   ├── kapu.py               — 4 immutable boundary predicates
│   ├── agent_schema.py        — **Agents as subgraphs** (capabilities/constraints/objectives/templates)
│   ├── kuleana.py            — Ed25519 witness protocol + crisis escalation
│   ├── hana.py               — Thermodynamic transaction model
│   ├── npu_compress.py       — Syntactic compression pipeline (<100 bytes)
│   ├── inventory.py          — Per-node resource inventory (kalo, ia, wai, fuel, cargo)
│   ├── monitor.py            — HTTP JSON monitoring endpoints
│   └── state_machine.py      — Node orchestrator (boot/run/shutdown)
├── agents/
│   ├── agent_zero.py         — Cognitive agent (perceive→decide→act + evolved routing)
│   ├── graph_agent.py         — Load agent anatomy from FalkorDB + compile executable DAG
│   ├── topology.py           — Runtime DAG compiler + Kuleana witness + Hana logging
│   ├── evolve_graph.py        — **Graph-space evolution** (mutate agent subgraphs via Cypher)
│   └── evolve.py             — Legacy AST mutation engine (kept for comparison)
├── transport/
│   └── reticulum_mesh.py     — RNS/LXMF mesh transport + NPU compression pipeline
├── tests/                    (17 test files, 140 tests)
├── docker/
│   ├── Dockerfile
│   ├── docker-compose.yml    — 4 nodes + FalkorDB
│   └── rns_config/           — Per-node Reticulum configs
├── main.py                   — Entry point with signal handling
├── requirements.txt
├── railway.toml / railway.json / Procfile
└── .dockerignore
```

## Architecture Cheat Sheet

### Dual Graph
- **Spatial Graph**: FalkorDB (Cypher) — nodes, proximity edges, supply chains
- **Temporal Graph**: Graphiti (graphiti-core[falkordb]) — episodic memory, entity chains
- Both share a single FalkorDB instance. No Neo4j.

### Resilience Pattern
All external I/O (FalkorDB, Graphiti) fails gracefully:
- `FalkorGraph` → `SpillQueue` (in-memory deque, maxlen=10000)
- `TemporalLedger` → `EntryBuffer` (in-memory deque, hash chain preserved)
- Drain cycles replay queued operations when the DB reconnects

### Data Flow
```
Sensor → NPU compress → msgpack → Reticulum/LXMF mesh → decode
→ Kapu check → Lagrangian score → FalkorDB upsert + Temporal ledger append
→ Agent Zero (strain detect → DAG compile → execute → evolve routing)

## Agents defined by topology

Graph Zero's design goal is that an "agent" is **data**, not a Python class.

- The agent is a rooted FalkorDB subgraph with capabilities, constraints,
  objectives, and templates.
- Python is a runtime that binds declared `kind`s to executable compilers.

Read: `docs/agents_by_topology.md`

→ Hana transaction (thermodynamic pricing → witness → execute → ledger)
```

### Key Constructors

```python
# FalkorDB spatial graph
FalkorGraph(host="127.0.0.1", port=6379, graph_name="ahupuaa", spill_max_size=10000)

# Temporal ledger (Graphiti + memory buffer)
TemporalLedger(falkor_host="127.0.0.1", falkor_port=6379, group_id="ahupuaa")

# Mesh transport
MeshNode(node_name="garden-001", on_delivery=callback_fn,
         interface_mode=InterfaceMode.TCP_CLIENT, config_dir="data/rns")

# Node orchestrator
AhupuaaNode(settings=load_settings())  # then .boot(), .run(), .shutdown()

# Cognitive agent
AgentZero(node_id="garden-001", kapu=KapuRegistry(), ledger=temporal_ledger,
          config=AgentConfig(strain_threshold=-0.5))

# Hana transactions
HanaLedger(temporal_ledger=ledger, falkor_graph=graph, kapu_registry=kapu,
           inventories={"garden-001": inv})  # debit/credit on execute

# NPU compression
CompressionPipeline(use_delta=True, delta_threshold=0.05, max_payload_bytes=100)

# Resource inventory
from core.inventory import create_inventory_for_role
inv = create_inventory_for_role("garden-001", "garden")  # kalo, wai, solar_w
inv.deposit("kalo", 10.0)
inv.withdraw("kalo", 5.0)

# Crisis escalation
from core.kuleana import EscalationManager
esc_mgr = EscalationManager()
esc = esc_mgr.evaluate("crisis-001", "boat-001", "power_failure", current_L=-3.5)
# esc.current_role → KONOHIKI (auto-escalates as L worsens)

# Monitoring server
from core.monitor import MonitorServer
monitor = MonitorServer(node, host="0.0.0.0", port=8080)
monitor.start()  # GET /health, /state, /inventory, /inventory/changes,
                 #     /ledger/tail, /mesh/peers, /kapu, /escalation, /agent, /hana/pending
```

### Config (all via env vars)
```
GZ_NODE_ID, GZ_NODE_NAME, GZ_NODE_ROLE (garden|harbor|boat|truck)
GZ_FALKOR_HOST, GZ_FALKOR_PORT, GZ_FALKOR_GRAPH, GZ_GRAPHITI_GROUP
GZ_MESH_MODE (tcp_server|tcp_client|lora), GZ_MESH_TCP_HOST, GZ_MESH_TCP_PORT
GZ_RNS_CONFIG_DIR, GZ_ANNOUNCE_INTERVAL
GZ_KINETIC_WEIGHT, GZ_STRAIN_WEIGHT, GZ_HEARTBEAT_SEC
GZ_SPILL_DRAIN_SEC, GZ_LEDGER_DRAIN_SEC
GZ_MONITOR_ENABLED (default true), GZ_MONITOR_HOST, GZ_MONITOR_PORT (default 8080)
```

### InterfaceMode Values
- `config/settings.py`: `TCP_SERVER`, `TCP_CLIENT`, `LORA`
- `transport/reticulum_mesh.py`: Same enum names, same values

## Key Design Decisions

1. **In-memory SpillQueue** (not SQLite) — `collections.deque(maxlen=N)`. Oldest drops if full. Thread-safe via `threading.Lock`.

2. **Graphiti with local clients** — graphiti-core requires LLM+embedder+cross-encoder. We provide `LocalLLMClient` (rule-based JSON extraction), `LocalEmbedder` (SHA-512 hash projection), `LocalCrossEncoder` (keyword overlap). Zero external APIs.

3. **Lagrangian physics** — Every node computes `L = K_tau - V`. Positive L = thriving, negative L = strained. Agent uses strain gradient to decide where to route resources.

4. **Hana cost pricing** — Transfers flowing WITH the Lagrangian gradient (abundance → scarcity) are cheaper. Transfers against the gradient cost more. Prevents gaming.

5. **Alpha Evolve hot-swap** — Agent Zero periodically runs AST evolution on the routing weight function. The best genome's compiled function replaces the live router at runtime.

6. **Kapu are immutable** — Can be added at startup, NEVER removed. Every ACT-type DAG task is checked against all Kapu before execution.

7. **Docker topology** — Garden node runs TCP server. Harbor, Boat, Tacoma connect as TCP clients. All share one FalkorDB. For real deployment, each has its own FalkorDB and connects via LoRa.

## What's Been Built and Working

- [x] FalkorDB spatial graph with resilient SpillQueue
- [x] Temporal ledger (Graphiti + in-memory buffer + hash chain)
- [x] Local LLM/Embedder/CrossEncoder for offline Graphiti
- [x] Lagrangian fitness function (L = K_tau - V)
- [x] 4 immutable Kapu boundary predicates
- [x] Ed25519 Kuleana witness protocol
- [x] Kuleana crisis escalation protocol (MAHIAI → LAWAIA → KONOHIKI → KAHUNA → ALII)
- [x] Hana thermodynamic transaction model (wired into state_machine)
- [x] NPU syntactic compression pipeline (wired into MeshNode)
- [x] Resource inventory model (per-role: garden, harbor, boat, truck)
- [x] HTTP monitoring endpoints (/health, /state, /inventory, /ledger/tail, /mesh/peers, /hana/pending, /kapu)
- [x] Reticulum/LXMF mesh transport with real RNS APIs
- [x] Agent Zero with strain detection + DAG execution
- [x] DAG executor with Kapu veto + Kuleana witness + Hana logging
- [x] Alpha Evolve AST mutation with live routing hot-swap
- [x] Node orchestrator (boot/run/shutdown lifecycle)
- [x] Docker simulation (4 nodes + FalkorDB)
- [x] Railway deployment configs
- [x] Inventory wired into state_machine (role-based, persisted to FalkorDB)
- [x] Inventory debit/credit on Hana transaction execute
- [x] EscalationManager wired into Agent Zero (auto-escalate + auto-resolve)
- [x] MonitorServer wired into main.py (GZ_MONITOR_PORT, GZ_MONITOR_ENABLED)
- [x] Monitor endpoints: /escalation, /agent, /inventory/changes

## What Could Be Built Next

### Integration gaps
- **Kuleana witness collection over mesh** — Witness signatures are checked in the DAG executor but there's no protocol for requesting/collecting signatures from other nodes over the mesh network.
- **Graphiti search queries** — The `GraphitiLayer` connects but doesn't expose temporal search. Add query methods to TemporalLedger.

### New features
- **Multi-hop routing** — Current mesh broadcasts to all known peers. Need shortest-path routing using FalkorDB graph topology.
- **Simulation harness** — A test runner that boots all 4 Docker nodes, injects synthetic sensor data, and validates that resources flow from abundance to scarcity.
- **Witness request protocol** — LXMF message type for requesting witness signatures, with timeout and escalation.

### Hardening
- **Integration tests with real FalkorDB** — Current tests mock FalkorDB (unreachable port). Add tests that spin up FalkorDB in Docker and verify actual Cypher execution.
- **Mesh integration tests** — Test actual Reticulum message delivery between two MeshNode instances.
- **Chaos testing** — Kill FalkorDB mid-operation, verify SpillQueue captures everything, restart and verify drain replays correctly.

## Dependencies

```
structlog, msgpack, falkordb, pydantic
graphiti-core[falkordb] (v0.28+)
rns, lxmf (Reticulum mesh)
PyNaCl (Ed25519 crypto)
pytest (testing)
```

## Running

```bash
# Tests
python -m pytest tests/ -v

# Single node (dev)
python main.py

# Docker simulation (4 nodes + FalkorDB)
cd docker && docker compose up --build

# Railway
railway up
```
