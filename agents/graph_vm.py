
"""agents/graph_vm.py

GraphVM interprets graph-defined TaskKinds as small, ordered programs.

We push as much as practical into FalkorDB:
  (:TaskKind {kind})
    -[:HAS_OP]->(:Op {order, op, args_json})

The runtime keeps only:
  - a small opcode interpreter
  - privileged syscalls (signing/time/uuid)
  - One Gate enforcement when applying emitted mutations

This is the maximum "everything in the graph" you can do without trying to
store the interpreter in the graph (which would break bootstrap + safety).
"""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

from core.kuleana import Proposal, Role, SigningKey, WitnessSignature, VerifyKey
from core.validity import (
    Certificate,
    CertificateClass,
    KuleanaProof,
    Mutation,
    Provenance,
    ProvenanceType,
)


def _now_ms() -> int:
    return int(time.time() * 1000)


@dataclass
class OpDef:
    order: int
    op: str
    args: Dict[str, Any]



# Built-in fallback programs (used when graph is unavailable in unit tests
# or when FalkorDB is offline/unreachable at runtime).
DEFAULT_PROGRAMS: Dict[str, List[OpDef]] = {
    "propose_transfer": [
        OpDef(order=10, op="make_proposal", args={
            "source_id":"$ctx.source_id",
            "dest_id":"$ctx.target_id",
            "resource":"$params.resource",
            "quantity":"$params.quantity",
            "urgency":"$params.urgency",
            "proposed_by":"$ctx.node_id",
            "role":"konohiki",
            "action":"harvest_crop",
        }),
    ],
    "verify_witness": [
        OpDef(order=10, op="sign_witness", args={"witness_id":"$ctx.witness_id","class":"$params.certificate_class","witness_role":"$params.witness_role"}),
    ],
    "execute_transfer": [
        OpDef(order=5, op="uuid", args={"key":"shipment_id"}),
        OpDef(order=6, op="now_ms", args={"key":"created_ms"}),
        OpDef(order=10, op="emit_mutation_template", args={
            "declared_labels_touched":["Shipment"],
            "cypher":"""
                MERGE (s:Shipment {id:$shipment_id})
                SET s.created_ms=$created_ms,
                    s.source_id=$source_id,
                    s.dest_id=$dest_id,
                    s.resource=$resource,
                    s.qty=$qty,
                    s.proposal_id=$proposal_id
                RETURN s.id AS id
            """,
            "params":{
                "shipment_id":"$ctx.shipment_id",
                "created_ms":"$ctx.created_ms",
                "source_id":"$ctx.proposal.params.source_id",
                "dest_id":"$ctx.proposal.params.dest_id",
                "resource":"$ctx.proposal.params.resource",
                "qty":"$ctx.proposal.params.quantity",
                "proposal_id":"$ctx.proposal_id",
            }
        }),
    ],
"log_episode": [
        OpDef(order=10, op="now_ms", args={"key":"episode_logged_ms"}),
    ],
}
class GraphVM:
    def __init__(self, falkor_graph=None):
        self.fg = falkor_graph

    def load_ops(self, task_kind: str) -> List[OpDef]:
        if self.fg is None:
            return list(DEFAULT_PROGRAMS.get(task_kind, []))

        cypher = """
        MATCH (tk:TaskKind {kind:$kind})-[:HAS_OP]->(op:Op)
        RETURN op.order AS order, op.op AS op, op.args_json AS args_json
        ORDER BY order ASC
        """
        rows = self.fg.query(cypher, {"kind": task_kind})
        ops: List[OpDef] = []
        for r in rows:
            args = {}
            if r.get("args_json"):
                try:
                    args = json.loads(r["args_json"])
                except Exception:
                    args = {}
            ops.append(OpDef(order=int(r["order"]), op=str(r["op"]), args=args))
        return ops

    def run_task(self, ctx: Dict[str, Any], task_kind: str, params: Dict[str, Any]) -> Dict[str, Any]:
        ops = self.load_ops(task_kind)
        if not ops:
            return {"status": "NOOP", "reason": f"unknown task kind: {task_kind}"}

        # Local frame for params + scoped variables.
        local = {"params": params, "vars": {}}

        result: Dict[str, Any] = {}
        for opdef in ops:
            out = self._exec_op(opdef, ctx, local)
            if isinstance(out, dict):
                ctx.update(out)
                result.update(out)

        return {"status": "OK", **result}

    def _resolve(self, val: Any, ctx: Dict[str, Any], local: Dict[str, Any]) -> Any:
        """Resolve $ctx.* or $params.* references with dotted path support."""
        if isinstance(val, str):
            if val.startswith("$ctx."):
                path = val[5:].split(".")
                cur: Any = ctx
                for part in path:
                    if isinstance(cur, dict):
                        cur = cur.get(part)
                    else:
                        cur = getattr(cur, part, None)
                    if cur is None:
                        break
                return cur
            if val.startswith("$params."):
                return local["params"].get(val[8:])
            if val.startswith("$vars."):
                return local["vars"].get(val[6:])
        return val

    def _truthy(self, v: Any) -> bool:
        if v is None:
            return False
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, float)):
            return v != 0
        if isinstance(v, str):
            return v.lower() not in ("", "0", "false", "no", "null", "none")
        if isinstance(v, (list, dict, tuple, set)):
            return len(v) > 0
        return True

    def _eval_cond(self, cond: Dict[str, Any], ctx: Dict[str, Any], local: Dict[str, Any]) -> bool:
        """Evaluate a simple condition spec."""
        op = str(cond.get("op") or "exists").lower()
        if op == "exists":
            v = self._resolve(cond.get("value"), ctx, local)
            return v is not None
        a = self._resolve(cond.get("a"), ctx, local)
        b = self._resolve(cond.get("b"), ctx, local)
        try:
            if op == "eq":
                return a == b
            if op == "ne":
                return a != b
            if op == "gt":
                return float(a) > float(b)
            if op == "gte":
                return float(a) >= float(b)
            if op == "lt":
                return float(a) < float(b)
            if op == "lte":
                return float(a) <= float(b)
            if op == "in":
                return a in (b or [])
        except Exception:
            return False
        return False

    def _run_inline_ops(self, ops: Sequence[Dict[str, Any]], ctx: Dict[str, Any], local: Dict[str, Any]) -> None:
        for raw in ops:
            opdef = OpDef(order=int(raw.get("order", 0)), op=str(raw.get("op")), args=raw.get("args") or {})
            self._exec_op(opdef, ctx, local)

    def _exec_op(self, opdef: OpDef, ctx: Dict[str, Any], local: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        op = opdef.op
        a = opdef.args or {}

        if op == "set":
            ctx[a["key"]] = self._resolve(a.get("value"), ctx, local)
            return None

        if op == "set_var":
            local["vars"][a["key"]] = self._resolve(a.get("value"), ctx, local)
            return None

        if op == "math":
            fn = str(a.get("fn") or a.get("op") or "add").lower()
            x = self._resolve(a.get("a"), ctx, local)
            y = self._resolve(a.get("b"), ctx, local)
            key = a.get("key", "math")
            try:
                if fn == "add":
                    ctx[key] = float(x) + float(y)
                elif fn == "sub":
                    ctx[key] = float(x) - float(y)
                elif fn == "mul":
                    ctx[key] = float(x) * float(y)
                elif fn == "div":
                    ctx[key] = float(x) / float(y)
                elif fn == "clamp":
                    lo = float(self._resolve(a.get("lo", 0), ctx, local))
                    hi = float(self._resolve(a.get("hi", 1), ctx, local))
                    v = float(x)
                    ctx[key] = max(lo, min(hi, v))
                else:
                    raise ValueError(f"unknown math fn: {fn}")
            except Exception:
                ctx[key] = None
            return None

        if op == "if":
            cond = a.get("cond") or {}
            ok = self._eval_cond(cond, ctx, local)
            if ok:
                self._run_inline_ops(a.get("then") or [], ctx, local)
            else:
                self._run_inline_ops(a.get("else") or [], ctx, local)
            return None

        if op == "call_task":
            kind = str(self._resolve(a.get("kind"), ctx, local) or "")
            if not kind:
                raise RuntimeError("call_task requires kind")
            pmap = a.get("params") or {}
            sub_params: Dict[str, Any] = {}
            for k, v in pmap.items():
                sub_params[k] = self._resolve(v, ctx, local)
            out = self.run_task(ctx, kind, sub_params)
            if a.get("store"):
                ctx[str(a["store"])] = out
            return None

        if op == "graph_query":
            if self.fg is None:
                ctx[a.get("key", "rows")] = []
                return None
            cypher = a.get("cypher")
            if not cypher:
                raise RuntimeError("graph_query requires cypher")
            pmap = a.get("params") or {}
            qparams: Dict[str, Any] = {}
            for k, v in pmap.items():
                qparams[k] = self._resolve(v, ctx, local)
            rows = self.fg.query(cypher, qparams)
            mode = str(a.get("mode") or "all").lower()
            key = a.get("key", "rows")
            if mode == "first":
                ctx[key] = rows[0] if rows else None
            else:
                ctx[key] = rows
            return None

        if op == "require":
            cond = a.get("cond")
            if isinstance(cond, dict):
                ok = self._eval_cond(cond, ctx, local)
            else:
                ok = self._truthy(self._resolve(cond, ctx, local))
            if not ok:
                raise RuntimeError(str(a.get("message") or "require failed"))
            return None

        if op == "uuid":
            ctx[a.get("key", "uuid")] = str(uuid.uuid4())
            return None

        if op == "now_ms":
            ctx[a.get("key", "now_ms")] = _now_ms()
            return None

        if op == "make_proposal":
            # core.kuleana.Proposal is an action-oriented object; it is the thing witnesses sign.
            source = str(self._resolve(a.get("source_id", ""), ctx, local) or "")
            dest = str(self._resolve(a.get("dest_id", ""), ctx, local) or "")
            resource = str(self._resolve(a.get("resource", "food"), ctx, local) or "food")
            qty = self._resolve(a.get("qty"), ctx, local)
            if qty is None:
                qty = self._resolve(a.get("quantity", 0.0), ctx, local)
            qty = float(qty or 0.0)
            urgency = float(self._resolve(a.get("urgency", 0.5), ctx, local) or 0.5)
            proposer_id = str(self._resolve(a.get("proposed_by", a.get("proposer_id", "agent")), ctx, local) or "agent")
            action = str(self._resolve(a.get("action", "harvest_crop"), ctx, local) or "harvest_crop")

            # A simple placeholder for moral-physics scoring; real scoring is terrain-dependent.
            lagrangian_delta = float(self._resolve(a.get("lagrangian_delta", 0.0), ctx, local) or 0.0)

            proposal = Proposal(
                action=action,
                affected_nodes=[source, dest],
                lagrangian_delta=lagrangian_delta,
                proposed_by=proposer_id,
                params={"source_id": source, "dest_id": dest, "resource": resource, "quantity": qty, "urgency": urgency},
            )
            ctx["proposal"] = proposal
            ctx["proposal_id"] = str(uuid.uuid4())
            return None

        if op == "sign_witness":
            proposal: Proposal = ctx.get("proposal")
            if proposal is None:
                raise RuntimeError("sign_witness requires ctx['proposal']")

            witness_id = str(self._resolve(a.get("witness_id", "$ctx.witness_id"), ctx, local) or ctx.get("witness_id") or "witness")
            role_val = self._resolve(a.get("witness_role", "$params.witness_role"), ctx, local)
            try:
                wrole = Role(str(role_val).lower())
            except Exception:
                wrole = Role.MAHIAI

            sk = ctx.get("witness_signing_key") or SigningKey(secret=os.urandom(32), signer_id=witness_id, role=wrole)
            signed = sk.sign(proposal)  # returns a WitnessSignature
            witness_sig = WitnessSignature(signer_id=witness_id, role=wrole, signature=signed.signature)

            import core.kuleana as _k
            vk = VerifyKey(sk.verify_key_bytes) if getattr(_k, "_NACL_AVAILABLE", False) else VerifyKey(sk.verify_key_bytes, use_hmac_secret=sk.verify_key_bytes)
            proof = KuleanaProof(proposal=proposal, witness=witness_sig, verify_key=vk)
            cert = Certificate(
                cclass=CertificateClass(str(self._resolve(a.get("class", "B"), ctx, local))),
                provenance=Provenance(ptype=ProvenanceType.WITNESS, by=witness_id),
                kuleana=proof,
                witness_ids=(witness_id,),
            )
            ctx["certificate"] = cert
            return None

        if op == "emit_mutation_template":
            cypher = a.get("cypher")
            if not cypher:
                raise RuntimeError("emit_mutation_template requires cypher")
            pmap = a.get("params", {})
            cy_params: Dict[str, Any] = {}
            for k, v in pmap.items():
                cy_params[k] = self._resolve(v, ctx, local)
            declared = tuple(a.get("declared_labels_touched") or ())
            cert = ctx.get("certificate")
            if cert is not None:
                prov = Provenance(ptype=cert.provenance.ptype, by=cert.provenance.by)
            else:
                prov = Provenance(ptype=ProvenanceType.INFERENCE, by=str(ctx.get("node_id") or ctx.get("agent_id") or "agent"))
            mut = Mutation(
                description="graphvm_mutation",
                cypher=cypher,
                params=cy_params,
                provenance=prov,
                declared_labels_touched=declared,
            )
            return {"mutation": mut}

        if op == "apply_mutation":
            if self.fg is None:
                return {"applied": False, "reason": "no_graph"}
            cypher = a.get("cypher")
            if not cypher:
                raise RuntimeError("apply_mutation requires cypher")
            pmap = a.get("params", {})
            cy_params: Dict[str, Any] = {}
            for k, v in pmap.items():
                cy_params[k] = self._resolve(v, ctx, local)
            declared = tuple(a.get("declared_labels_touched") or ())
            cert = ctx.get("certificate")
            if cert is not None:
                prov = Provenance(ptype=cert.provenance.ptype, by=cert.provenance.by)
            else:
                prov = Provenance(ptype=ProvenanceType.INFERENCE, by=str(ctx.get("node_id") or ctx.get("agent_id") or "agent"))
            mut = Mutation(
                description=str(a.get("description") or "graphvm_apply_mutation"),
                cypher=cypher,
                params=cy_params,
                provenance=prov,
                declared_labels_touched=declared,
            )
            out = self.fg.apply_mutation(mut, certificate=cert)
            ctx[a.get("key", "apply_mutation")] = out
            return None

        return None
