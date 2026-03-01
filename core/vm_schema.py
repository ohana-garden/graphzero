
"""core/vm_schema.py

Seeds graph-native task semantics (TaskKinds + Op programs).

We push as much behavior as practical into FalkorDB:
  - TaskKinds are data
  - Op programs are data
  - Plan templates reference TaskKinds by kind

The runtime keeps only:
  - the GraphVM interpreter
  - privileged syscalls (signing/time/uuid)
  - the One Gate enforcement

This makes task behavior auditable and evolvable in graph-space while keeping
the enforcement kernel anchored outside the graph.
"""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List

from core.validity import (
    Certificate,
    CertificateClass,
    Mutation,
    Provenance,
    ProvenanceType,
)


def _system_certificate() -> Certificate:
    # SYSTEM certificates bypass witness requirements for bootstrap seeding.
    return Certificate(
        cclass=CertificateClass.C,
        provenance=Provenance(ptype=ProvenanceType.SYSTEM, by="system"),
        kuleana=None,
        witness_ids=("system",),
    )


def seed_task_kinds(fg) -> None:
    """Idempotently seed the built-in TaskKinds into the graph."""
    cert = _system_certificate()

    # Seed opcode registry first so TaskKinds can be authored/discovered in-graph.
    seed_opcode_registry(fg)

    programs: Dict[str, List[Dict[str, Any]]] = {
        # Creates ctx.proposal from ctx/params
        "propose_transfer": [
            {"order": 10, "op": "make_proposal", "args": {
                "source_id": "$ctx.source_id",
                "dest_id": "$ctx.target_id",
                "resource": "$params.resource",
                "quantity": "$params.quantity",
                "urgency": "$params.urgency",
                "proposed_by": "$ctx.node_id",
                "role": "konohiki",
                "action": "harvest_crop",
            }},
        ],
        # Produces ctx.certificate (Class B witness)
        "verify_witness": [
            {"order": 10, "op": "sign_witness", "args": {
                "witness_id": "$ctx.witness_id",
                "class": "$params.certificate_class",
                "witness_role": "$params.witness_role",
            }},
        ],
        # Emits a Class B mutation to create/update a Shipment
        "execute_transfer": [
            {"order": 5, "op": "uuid", "args": {"key": "shipment_id"}},
            {"order": 6, "op": "now_ms", "args": {"key": "created_ms"}},
            {"order": 10, "op": "emit_mutation_template", "args": {
                "declared_labels_touched": ["Shipment"],
                "cypher": """
                    MERGE (s:Shipment {id:$shipment_id})
                    SET s.created_ms=$created_ms,
                        s.source_id=$source_id,
                        s.dest_id=$dest_id,
                        s.resource=$resource,
                        s.qty=$qty,
                        s.proposal_id=$proposal_id
                    RETURN s.id AS id
                """,
                "params": {
                    "shipment_id": "$ctx.shipment_id",
                    "created_ms": "$ctx.created_ms",
                    "source_id": "$ctx.proposal.params.source_id",
                    "dest_id": "$ctx.proposal.params.dest_id",
                    "resource": "$ctx.proposal.params.resource",
                    "qty": "$ctx.proposal.params.quantity",
                    "proposal_id": "$ctx.proposal.id",
                },
            }},
        ],
        "log_episode": [
            {"order": 10, "op": "now_ms", "args": {"key": "episode_logged_ms"}},
        ],
    }

    for kind, ops in programs.items():
        fg.apply_mutation(_mut_taskkind(kind), certificate=cert)
        for o in ops:
            fg.apply_mutation(_mut_op(kind, o["order"], o["op"], o["args"]), certificate=cert)


def seed_opcode_registry(fg) -> None:
    """Idempotently seed a discoverable opcode registry.

    The interpreter (agents/graph_vm.py) is the enforcement boundary; this
    registry is descriptive metadata so TaskKinds can be authored entirely as
    graph data.
    """
    cert = _system_certificate()
    opcodes: Dict[str, Dict[str, Any]] = {
        "set": {
            "doc": "Set ctx[key] = resolved(value).",
            "args": {"key": "str", "value": "any"},
            "privilege": "safe",
        },
        "set_var": {
            "doc": "Set local var vars[key] = resolved(value).",
            "args": {"key": "str", "value": "any"},
            "privilege": "safe",
        },
        "uuid": {
            "doc": "Generate UUID and store in ctx[key] (default 'uuid').",
            "args": {"key": "str?"},
            "privilege": "safe",
        },
        "now_ms": {
            "doc": "Store current epoch ms in ctx[key] (default 'now_ms').",
            "args": {"key": "str?"},
            "privilege": "safe",
        },
        "math": {
            "doc": "Compute simple numeric function and store in ctx[key].",
            "args": {"fn": "add|sub|mul|div|clamp", "a": "any", "b": "any?", "key": "str", "lo": "num?", "hi": "num?"},
            "privilege": "safe",
        },
        "if": {
            "doc": "Branch on cond; run then/else inline op lists.",
            "args": {"cond": "{op,a,b,value}", "then": "[op]", "else": "[op]"},
            "privilege": "safe",
        },
        "require": {
            "doc": "Raise (veto) if cond is false.",
            "args": {"cond": "any|{op,a,b,value}", "message": "str?"},
            "privilege": "safe",
        },
        "call_task": {
            "doc": "Invoke another TaskKind program as a subroutine.",
            "args": {"kind": "str", "params": "map?", "store": "str?"},
            "privilege": "safe",
        },
        "graph_query": {
            "doc": "Run read-only Cypher and store results in ctx[key].",
            "args": {"cypher": "str", "params": "map?", "key": "str", "mode": "all|first"},
            "privilege": "read",
        },
        "make_proposal": {
            "doc": "Construct ctx.proposal from ctx/params for witness signing.",
            "args": {"source_id": "any", "dest_id": "any", "resource": "any", "quantity": "any", "urgency": "any", "proposed_by": "any", "action": "str"},
            "privilege": "safe",
        },
        "sign_witness": {
            "doc": "Sign ctx.proposal; store ctx.certificate.",
            "args": {"witness_id": "any", "class": "A|B|C", "witness_role": "str"},
            "privilege": "crypto",
        },
        "emit_mutation_template": {
            "doc": "Emit a Mutation object (for executor to apply via One Gate).",
            "args": {"cypher": "str", "params": "map", "declared_labels_touched": "[label]"},
            "privilege": "write_template",
        },
        "apply_mutation": {
            "doc": "Apply a mutation immediately via One Gate (advanced).",
            "args": {"cypher": "str", "params": "map", "declared_labels_touched": "[label]", "key": "str?"},
            "privilege": "write",
        },
    }

    for name, meta in opcodes.items():
        fg.apply_mutation(_mut_opcode(name, meta), certificate=cert)


def _mut_taskkind(kind: str) -> Mutation:
    return Mutation(
        description="seed_taskkind",
        cypher="""
            MERGE (tk:TaskKind {kind:$kind})
            ON CREATE SET tk.created_ms=timestamp(), tk.schema_version=1
            RETURN tk.kind AS kind
        """,
        params={"kind": kind},
        provenance=Provenance(ptype=ProvenanceType.SYSTEM, by="system"),
        declared_labels_touched=("TaskKind",),
    )


def _mut_op(kind: str, order: int, op: str, args: Dict[str, Any]) -> Mutation:
    return Mutation(
        description="seed_op",
        cypher="""
            MATCH (tk:TaskKind {kind:$kind})
            MERGE (o:Op {kind:$kind, order:$order})
            SET o.op=$op, o.args_json=$args_json
            MERGE (tk)-[:HAS_OP]->(o)
            RETURN o.order AS order
        """,
        params={"kind": kind, "order": int(order), "op": op, "args_json": json.dumps(args)},
        provenance=Provenance(ptype=ProvenanceType.SYSTEM, by="system"),
        declared_labels_touched=("TaskKind", "Op"),
    )


def _mut_opcode(name: str, meta: Dict[str, Any]) -> Mutation:
    return Mutation(
        description="seed_opcode",
        cypher="""
            MERGE (o:Opcode {name:$name})
            ON CREATE SET o.created_ms=timestamp(), o.schema_version=1
            SET o.doc=$doc, o.arg_schema_json=$arg_schema, o.privilege=$priv
            RETURN o.name AS name
        """,
        params={
            "name": name,
            "doc": str(meta.get("doc") or ""),
            "arg_schema": json.dumps(meta.get("args") or {}),
            "priv": str(meta.get("privilege") or "safe"),
        },
        provenance=Provenance(ptype=ProvenanceType.SYSTEM, by="system"),
        declared_labels_touched=("Opcode",),
    )
