"""agents/graph_agent.py

Graph-defined agents.

This runtime loads an agent's *anatomy* (capabilities, constraints, objectives,
task templates) from the FalkorDB graph and compiles it into an executable DAG.

Key design choice
-----------------
The graph defines *what the agent is*.
Python defines *how to execute* known capability/task kinds.

When the DB is offline, loading cannot happen; we therefore do NOT silently
invent capabilities. Instead the runtime returns None and the node stays in a
"degraded" state (monitor reflects this). Tests rely on offline behaviour.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional

from agents.topology import DAGTopology, TaskNode, TaskType, TopologyCompiler
from agents.graph_vm import GraphVM
from core.agent_schema import (
    CYTHER_LOAD_AGENT,
    GraphAgentDef,
    agent_def_from_row,
)
from core.falkor_schema import FalkorGraph


@dataclass
class GraphAgentLoadResult:
    agent: GraphAgentDef
    raw_row: dict


class GraphAgentRuntime:
    """Load + compile a graph-defined agent."""

    def __init__(self, agent_id: str):
        self.agent_id = agent_id

    def load(self, fg: FalkorGraph) -> Optional[GraphAgentLoadResult]:
        if not fg.connected:
            return None

        res = fg.query(CYTHER_LOAD_AGENT, {"agent_id": self.agent_id})
        if not res:
            return None

        # FalkorDB client returns a ResultSet-like object.
        rows = None
        if isinstance(res, list):
            rows = res
        else:
            rows = getattr(res, "result_set", None) or getattr(res, "result", None)

        if not rows:
            return None

        # falkordb client may return list of dicts.
        row = rows[0]
        agent = agent_def_from_row(row)
        if not agent:
            return None
        return GraphAgentLoadResult(agent=agent, raw_row=row)

    def compile_plan(self, agent: GraphAgentDef, compiler: TopologyCompiler, context: dict) -> DAGTopology:
        """Compile a runnable plan from graph-defined capabilities.

        In the current v4 step, the graph defines *capabilities* and a plan
        template skeleton. The runtime binds capability kinds to compiler
        strategies.

        This is the critical inversion:
          - Python no longer decides "what the agent is".
          - The graph does.
          - Python only maps declared kinds -> executable machinery.
        """

        # If the agent defines task templates, compile *directly* from them.
        # This makes execution topology graph-native.
        if agent.task_templates:
            dag = DAGTopology(name=f"agent_plan_{agent.id}")
            dag.context = dict(context or {})
            vm = GraphVM(getattr(self, '_graph', None))

            # Build nodes keyed by template id so dependencies can reference ids.
            id_to_task: Dict[str, TaskNode] = {}
            for tt in agent.task_templates:
                kind = tt.task_type
                exec_fn = {}  # deprecated.get(kind)

                # Default mapping: proposal/witness/execute are ACT; others SENSE.
                ttype = TaskType.SENSE
                if kind in ("execute_transfer",):
                    ttype = TaskType.ACT
                elif kind in ("verify_witness",):
                    ttype = TaskType.SENSE
                elif kind in ("propose_transfer",):
                    ttype = TaskType.DECIDE

                def _make_executor(kind, params):
                    return lambda ctx, _k=kind, _p=params: vm.run_task(ctx, _k, _p)

                node = TaskNode(
                    task_type=ttype,
                    name=kind,
                    params=dict(tt.params or {}),
                    executor=_make_executor(kind, dict(tt.params or {})),
                )
                id_to_task[tt.id] = node
                dag.add_node(node)

            # Resolve dependencies (template.depends_on stores template IDs).
            for tt in agent.task_templates:
                node = id_to_task.get(tt.id)
                if not node:
                    continue
                node.dependencies = [id_to_task[d].task_id for d in (tt.depends_on or []) if d in id_to_task]

            return dag

        # Otherwise, fall back to capability-driven compilation.
        cap_kinds = {c.kind for c in agent.capabilities}
        if "balance_supply" in cap_kinds:
            return compiler.compile_resource_route(
                source_id=context.get("source_id", ""),
                target_id=context.get("target_id", ""),
                resource=context.get("resource", "food"),
                quantity=float(context.get("quantity", 0.0) or 0.0),
            )

        return DAGTopology(name=f"noop_{agent.id}")
