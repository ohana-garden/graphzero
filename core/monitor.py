"""
Graph Zero — Monitoring / Health JSON Endpoint

A lightweight HTTP server that exposes node state for debugging
and observability. No frontend — just a JSON API.

Endpoints:
    GET /health         — Basic health check
    GET /state          — Full node state (Lagrangian, energy, neighbors)
    GET /inventory      — Resource inventory levels
    GET /ledger/tail    — Recent temporal ledger entries
    GET /mesh/peers     — Known mesh peers
    GET /hana/pending   — Pending Hana transactions
    GET /kapu           — Registered Kapu boundaries
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import TYPE_CHECKING

import structlog

if TYPE_CHECKING:
    from core.state_machine import AhupuaaNode

log = structlog.get_logger("graph_zero.core.monitor")


class MonitorHandler(BaseHTTPRequestHandler):
    """HTTP request handler for the monitoring endpoints."""

    node: AhupuaaNode | None = None  # Set by MonitorServer

    def do_GET(self) -> None:
        path = self.path.rstrip("/")

        handlers = {
            "/health": self._health,
            "/state": self._state,
            "/inventory": self._inventory,
            "/inventory/changes": self._inventory_changes,
            "/ledger/tail": self._ledger_tail,
            "/mesh/peers": self._mesh_peers,
            "/hana/pending": self._hana_pending,
            "/kapu": self._kapu,
            "/escalation": self._escalation,
            "/agent": self._agent_status,
        }

        handler = handlers.get(path)
        if handler:
            try:
                data = handler()
                self._respond(200, data)
            except Exception as exc:
                self._respond(500, {"error": str(exc)})
        else:
            self._respond(404, {
                "error": "not_found",
                "endpoints": list(handlers.keys()),
            })

    def _respond(self, status: int, data: dict) -> None:
        body = json.dumps(data, indent=2, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _health(self) -> dict:
        node = self.node
        if not node:
            return {"status": "no_node"}
        return {
            "status": "ok",
            "node_id": node.state.node_id,
            "uptime_sec": round(time.time() - node.state.last_heartbeat, 1) if node.state.last_heartbeat else 0,
            "graph_connected": node.graph.connected if node.graph else False,
            "ledger_connected": node.ledger.connected if node.ledger else False,
            "neighbors": len(node.state.neighbors),
        }

    def _state(self) -> dict:
        node = self.node
        if not node:
            return {}
        return {
            "node_id": node.state.node_id,
            "node_name": node.state.node_name,
            "role": node.state.role.value,
            "lat": node.state.lat,
            "lon": node.state.lon,
            "energy_w": node.state.energy_w,
            "energy_min_w": node.state.energy_min_w,
            "lagrangian_L": round(node.state.lagrangian_L, 4),
            "neighbor_count": len(node.state.neighbors),
            "neighbors": {
                nid: {
                    "L": nsv.get("L"),
                    "e": nsv.get("e"),
                    "conn": nsv.get("conn"),
                }
                for nid, nsv in node.state.neighbors.items()
            },
            "graph_connected": node.graph.connected if node.graph else False,
            "spill_queue_size": node.graph.spill_queue_size if node.graph else 0,
            "ledger_count": node.ledger.count() if node.ledger else 0,
            "hana_pending": node.hana.pending_count if node.hana else 0,
        }

    def _inventory(self) -> dict:
        node = self.node
        if not node:
            return {}
        # Inventory is on the node state if wired
        inv = getattr(node.state, "inventory", None)
        if inv:
            return {
                "node_id": node.state.node_id,
                "resources": inv.to_dict(),
                "total": round(inv.total_resources, 2),
            }
        return {"node_id": node.state.node_id, "resources": {}}

    def _ledger_tail(self) -> dict:
        node = self.node
        if not node or not node.ledger:
            return {"entries": []}
        entries = node.ledger.tail(20)
        return {
            "count": node.ledger.count(),
            "entries": [
                {
                    "seq": e.seq,
                    "type": e.entry_type,
                    "source": e.source_node,
                    "target": e.target_node,
                    "action": e.action,
                    "resource": e.resource,
                    "quantity": e.quantity,
                    "hana_cost": e.hana_cost,
                    "ts": e.timestamp,
                }
                for e in entries
            ],
        }

    def _mesh_peers(self) -> dict:
        node = self.node
        if not node:
            return {"peers": []}
        mesh = getattr(node, "_mesh", None)
        if mesh and hasattr(mesh, "peers"):
            return {
                "node_id": node.state.node_id,
                "peer_count": mesh.peers.count,
                "peer_hashes": mesh.peers.get_peer_hashes(),
            }
        return {"node_id": node.state.node_id, "peer_count": 0, "peers": []}

    def _hana_pending(self) -> dict:
        node = self.node
        if not node or not node.hana:
            return {"pending": []}
        hana = node.hana
        pending = list(hana._pending.values())
        return {
            "count": len(pending),
            "pending": [
                {
                    "tx_id": tx.tx_id,
                    "type": tx.tx_type.value,
                    "source": tx.source_node,
                    "target": tx.target_node,
                    "resource": tx.resource,
                    "qty": tx.quantity,
                    "hana_cost": round(tx.hana_cost, 4),
                    "status": tx.status.value,
                    "proposed_at": tx.proposed_at,
                }
                for tx in pending
            ],
        }

    def _kapu(self) -> dict:
        node = self.node
        if not node:
            return {"kapu": []}
        return {
            "count": len(node.kapu.all_kapu),
            "kapu": [
                {
                    "id": k.kapu_id,
                    "name": k.name,
                    "category": k.category.value,
                    "description": k.description,
                }
                for k in node.kapu.all_kapu
            ],
        }

    def _inventory_changes(self) -> dict:
        node = self.node
        if not node:
            return {"changes": []}
        inv = getattr(node.state, "inventory", None)
        if inv:
            return {
                "node_id": node.state.node_id,
                "changes": inv.get_change_log(50),
            }
        return {"node_id": node.state.node_id, "changes": []}

    def _escalation(self) -> dict:
        node = self.node
        if not node:
            return {"active": [], "history": []}
        agent = getattr(node, "_agent", None)
        if agent and hasattr(agent, "escalation_manager"):
            esc = agent.escalation_manager
            return {
                "active_count": esc.active_count,
                "active": [
                    {
                        "crisis_id": e.crisis_id,
                        "node": e.crisis_node,
                        "type": e.crisis_type,
                        "level": e.current_level,
                        "role": e.current_role.value,
                        "L_start": round(e.lagrangian_at_start, 4),
                        "started_at": e.started_at,
                        "is_max": e.is_max_escalation,
                    }
                    for e in esc.get_active()
                ],
                "history": [
                    {
                        "crisis_id": e.crisis_id,
                        "node": e.crisis_node,
                        "level": e.current_level,
                        "resolved": e.resolved,
                    }
                    for e in esc.get_history(20)
                ],
            }
        return {"active": [], "history": []}

    def _agent_status(self) -> dict:
        node = self.node
        if not node:
            return {}
        agent = getattr(node, "_agent", None)
        if not agent:
            return {"status": "no_agent"}
        result = {
            "node_id": node.state.node_id,
            "active_dags": agent.active_dag_count,
            "neighbors": agent.get_neighbor_count(),
        }
        if agent.escalation_manager:
            result["active_crises"] = agent.escalation_manager.active_count
        if agent.evolved_router:
            er = agent.evolved_router
            result["evolution"] = {
                "best_genome": er.best_genome.genome_id,
                "best_fitness": round(er.best_fitness, 4),
                "generations": er.generations_run,
            }
        return result

    def log_message(self, format, *args) -> None:
        """Suppress default HTTP access logs."""
        pass


class MonitorServer:
    """
    Runs the monitoring HTTP server in a background thread.
    Attaches to an AhupuaaNode for data access.
    """

    def __init__(self, node: AhupuaaNode, host: str = "0.0.0.0", port: int = 8080):
        self._node = node
        self._host = host
        self._port = port
        self._server: HTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        MonitorHandler.node = self._node
        self._server = HTTPServer((self._host, self._port), MonitorHandler)
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="monitor",
            daemon=True,
        )
        self._thread.start()
        log.info("monitor_started", host=self._host, port=self._port)

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
        log.info("monitor_stopped")
