"""core/agent_schema.py

Graph-native agent ontology.

This module defines the *schema* and *Cypher programs* used to represent
agents as subgraphs inside FalkorDB.

Design intent
-------------
An "agent" is not a Python class. It is a rooted subgraph:

  (:Agent {id})
     -[:HAS_CAPABILITY]->(:Capability {...})
     -[:BOUND_BY]->(:Constraint {...})
     -[:PURSUES]->(:Objective {...})
     -[:EMITS_TEMPLATE]->(:PlanTemplate)
     -[:HAS_TASK_TEMPLATE]->(:TaskTemplate {...})

Python remains a runtime for execution *only*. The agent's identity and
composition live in the graph.

Tests in this repo avoid requiring a live FalkorDB instance; therefore this
module focuses on generating Cypher and providing pure-Python dataclasses that
can be constructed from query results OR from fixtures.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class CapabilityDef:
    """A capability is an executable skill. Runtime binds `kind` to a handler."""

    id: str
    kind: str
    params: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ConstraintDef:
    """Hard veto rule references Kapu/Kuleana/Hana domains."""

    id: str
    kind: str
    params: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ObjectiveDef:
    """Scalar objective input; runtime combines these into a fitness function."""

    id: str
    kind: str
    weight: float = 1.0
    params: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TaskTemplateDef:
    """Template that can be compiled into a DAG TaskNode."""

    id: str
    task_type: str
    params: Dict[str, Any] = field(default_factory=dict)
    depends_on: List[str] = field(default_factory=list)


@dataclass
class GraphAgentDef:
    """Fully materialized agent definition (root + subgraph parts)."""

    id: str
    name: str
    role: str
    capabilities: List[CapabilityDef] = field(default_factory=list)
    constraints: List[ConstraintDef] = field(default_factory=list)
    objectives: List[ObjectiveDef] = field(default_factory=list)
    task_templates: List[TaskTemplateDef] = field(default_factory=list)


def cypher_seed_default_agent(agent_id: str, name: str, role: str) -> List[tuple[str, Dict[str, Any]]]:
    """Return a list of Cypher statements to seed a minimal agent subgraph."""

    ops: List[tuple[str, Dict[str, Any]]] = []

    ops.append(
        (
            """
MERGE (a:Agent {id: $agent_id})
SET a.name = $name,
    a.role = $role,
    a.schema_version = 1,
    a.updated_at = timestamp()
RETURN a
""".strip(),
            {"agent_id": agent_id, "name": name, "role": role},
        )
    )

    ops.append(
        (
            """
MATCH (a:Agent {id: $agent_id})
MERGE (c:Capability {id: $cap_id})
SET c.kind = $kind,
    c.params = $params,
    c.updated_at = timestamp()
MERGE (a)-[:HAS_CAPABILITY]->(c)
RETURN c
""".strip(),
            {
                "agent_id": agent_id,
                "cap_id": f"{agent_id}::cap::balance_supply",
                "kind": "balance_supply",
                "params": {"max_tasks": 32},
            },
        )
    )

    for kind in ("kapu_survival_floor", "kapu_stale_data_veto"):
        ops.append(
            (
                """
MATCH (a:Agent {id: $agent_id})
MERGE (k:Constraint {id: $cid})
SET k.kind = $kind,
    k.params = $params,
    k.updated_at = timestamp()
MERGE (a)-[:BOUND_BY]->(k)
RETURN k
""".strip(),
                {
                    "agent_id": agent_id,
                    "cid": f"{agent_id}::constraint::{kind}",
                    "kind": kind,
                    "params": {},
                },
            )
        )

    ops.append(
        (
            """
MATCH (a:Agent {id: $agent_id})
MERGE (o:Objective {id: $oid})
SET o.kind = $kind,
    o.weight = $weight,
    o.params = $params,
    o.updated_at = timestamp()
MERGE (a)-[:PURSUES]->(o)
RETURN o
""".strip(),
            {
                "agent_id": agent_id,
                "oid": f"{agent_id}::obj::lagrangian_strain",
                "kind": "lagrangian_strain",
                "weight": 1.0,
                "params": {},
            },
        )
    )

    ops.append(
        (
            """
MATCH (a:Agent {id: $agent_id})
MERGE (p:PlanTemplate {id: $pid})
SET p.kind = $kind,
    p.updated_at = timestamp()
MERGE (a)-[:EMITS_TEMPLATE]->(p)
RETURN p
""".strip(),
            {"agent_id": agent_id, "pid": f"{agent_id}::plan::default", "kind": "default"},
        )
    )

    # NOTE: depends_on is stored as a list of *TaskTemplate ids*.
    tid_prop = f"{agent_id}::task::propose_transfer"
    tid_verify = f"{agent_id}::task::verify_witness"
    tid_exec = f"{agent_id}::task::execute_transfer"
    tid_log = f"{agent_id}::task::log_episode"

    task_defs = [
        (tid_prop, "propose_transfer", {}, []),
        (
            tid_verify,
            "verify_witness",
            {"certificate_class": "B", "witness_role": "mahiai"},
            [tid_prop],
        ),
        (
            tid_exec,
            "execute_transfer",
            {"requires_certificate": True},
            [tid_verify],
        ),
        (tid_log, "log_episode", {}, [tid_exec]),
    ]
    for tid, task_type, tparams, deps in task_defs:
        ops.append(
            (
                """
MATCH (p:PlanTemplate {id: $pid})
MERGE (t:TaskTemplate {id: $tid})
SET t.task_type = $task_type,
    t.params = $params,
    t.depends_on = $depends_on,
    t.updated_at = timestamp()
MERGE (p)-[:HAS_TASK_TEMPLATE]->(t)
RETURN t
""".strip(),
                {
                    "pid": f"{agent_id}::plan::default",
                    "tid": tid,
                    "task_type": task_type,
                    "params": tparams,
                    "depends_on": deps,
                },
            )
        )

    return ops


CYTHER_LOAD_AGENT = """
MATCH (a:Agent {id: $agent_id})
OPTIONAL MATCH (a)-[:HAS_CAPABILITY]->(c:Capability)
OPTIONAL MATCH (a)-[:BOUND_BY]->(k:Constraint)
OPTIONAL MATCH (a)-[:PURSUES]->(o:Objective)
OPTIONAL MATCH (a)-[:EMITS_TEMPLATE]->(p:PlanTemplate)
OPTIONAL MATCH (p)-[:HAS_TASK_TEMPLATE]->(t:TaskTemplate)
RETURN a,
       collect(DISTINCT c) AS capabilities,
       collect(DISTINCT k) AS constraints,
       collect(DISTINCT o) AS objectives,
       collect(DISTINCT t) AS task_templates
""".strip()


def agent_def_from_row(row: Dict[str, Any]) -> Optional[GraphAgentDef]:
    """Convert a Falkor query row into a GraphAgentDef."""

    a = row.get("a")
    if not a:
        return None

    def _prop(node: Any, key: str, default: Any = None) -> Any:
        try:
            return node.get(key, default)  # type: ignore[attr-defined]
        except Exception:
            return getattr(node, key, default)

    agent = GraphAgentDef(
        id=_prop(a, "id"),
        name=_prop(a, "name", ""),
        role=_prop(a, "role", ""),
    )

    for c in row.get("capabilities", []) or []:
        agent.capabilities.append(
            CapabilityDef(
                id=_prop(c, "id"),
                kind=_prop(c, "kind"),
                params=_prop(c, "params", {}) or {},
            )
        )

    for k in row.get("constraints", []) or []:
        agent.constraints.append(
            ConstraintDef(
                id=_prop(k, "id"),
                kind=_prop(k, "kind"),
                params=_prop(k, "params", {}) or {},
            )
        )

    for o in row.get("objectives", []) or []:
        agent.objectives.append(
            ObjectiveDef(
                id=_prop(o, "id"),
                kind=_prop(o, "kind"),
                weight=float(_prop(o, "weight", 1.0) or 1.0),
                params=_prop(o, "params", {}) or {},
            )
        )

    for t in row.get("task_templates", []) or []:
        agent.task_templates.append(
            TaskTemplateDef(
                id=_prop(t, "id"),
                task_type=_prop(t, "task_type"),
                params=_prop(t, "params", {}) or {},
                depends_on=list(_prop(t, "depends_on", []) or []),
            )
        )

    return agent
