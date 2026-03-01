"""
Graph Zero — Main Entry Point

Boots a single Ahupua'a node, attaches the Agent Zero cognitive
layer, and runs until interrupted.

All configuration comes from environment variables (see config/settings.py).
In Docker, these are injected via docker-compose.yml.
"""

from __future__ import annotations

import signal
import sys
import time

import structlog

# ---------------------------------------------------------------------------
# Configure structlog FIRST, before any other module imports it
# ---------------------------------------------------------------------------

structlog.configure(
    processors=[
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.dev.ConsoleRenderer() if sys.stderr.isatty() else structlog.processors.JSONRenderer(),
    ],
    wrapper_class=structlog.make_filtering_bound_logger(0),  # DEBUG level
    context_class=dict,
    logger_factory=structlog.PrintLoggerFactory(),
    cache_logger_on_first_use=True,
)

log = structlog.get_logger("graph_zero.main")

# Now import application modules
from agents.agent_zero import AgentZero, AgentConfig
from config.settings import load_settings
from core.monitor import MonitorServer
from core.state_machine import AhupuaaNode


def main() -> None:
    settings = load_settings()

    log.info(
        "graph_zero_starting",
        node_id=settings.node.node_id,
        node_name=settings.node.node_name,
        role=settings.node.node_role.value,
    )

    # Boot the node (graph + ledger + mesh)
    node = AhupuaaNode(settings=settings)
    node.boot()

    # Attach the cognitive agent
    agent = AgentZero(
        node_id=settings.node.node_id,
        kapu=node.kapu,
        ledger=node.ledger,
        falkor_graph=node.graph,
        graph_agent_id=f"agent::{settings.node.node_id}",
        config=AgentConfig(
            max_active_dags=settings.agent.max_subagents,
            max_dag_depth=settings.agent.max_dag_depth,
            strain_threshold=settings.agent.strain_threshold,
        ),
    )
    node.set_agent(agent)

    # Start the monitoring HTTP endpoint
    monitor = None
    if settings.monitor.enabled:
        monitor = MonitorServer(
            node=node,
            host=settings.monitor.host,
            port=settings.monitor.port,
        )
        monitor.start()

    # Start the main loop
    node.run()

    log.info(
        "graph_zero_running",
        node_id=settings.node.node_id,
        graph=node.graph.connected if node.graph else False,
        ledger=node.ledger.connected if node.ledger else False,
        monitor_port=settings.monitor.port if settings.monitor.enabled else None,
    )

    # Graceful shutdown on SIGINT/SIGTERM
    shutdown_event = False

    def _shutdown(signum, frame):
        nonlocal shutdown_event
        if not shutdown_event:
            shutdown_event = True
            log.info("shutdown_signal_received", signal=signum)
            if monitor:
                monitor.stop()
            node.shutdown()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    # Block main thread until shutdown
    try:
        while not shutdown_event:
            time.sleep(1)
    except KeyboardInterrupt:
        _shutdown(signal.SIGINT, None)

    log.info("graph_zero_exited", node_id=settings.node.node_id)


if __name__ == "__main__":
    main()
