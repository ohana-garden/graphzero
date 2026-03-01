from agents.graph_vm import GraphVM


class StubFG:
    def __init__(self, ops_rows):
        self._ops_rows = ops_rows
        self.queries = []
        self.mutations = []

    def query(self, cypher, params=None, **kwargs):
        self.queries.append((cypher, params))
        # GraphVM.load_ops queries TaskKind ops by kind.
        if "MATCH (tk:TaskKind" in cypher:
            return self._ops_rows
        return []

    def apply_mutation(self, mut, certificate=None):
        self.mutations.append((mut, certificate))
        return {"applied": True}


def test_graph_vm_can_execute_graph_defined_math_and_branching():
    # Program:
    #   z = 2 + 3
    #   if z > 4: ok=True else ok=False
    ops_rows = [
        {"order": 10, "op": "math", "args_json": '{"fn":"add","a":2,"b":3,"key":"z"}'},
        {
            "order": 20,
            "op": "if",
            "args_json": '{"cond":{"op":"gt","a":"$ctx.z","b":4},"then":[{"op":"set","args":{"key":"ok","value":true}}],"else":[{"op":"set","args":{"key":"ok","value":false}}]}'
        },
    ]

    fg = StubFG(ops_rows)
    vm = GraphVM(falkor_graph=fg)

    ctx = {}
    out = vm.run_task(ctx, "custom_math", params={})

    assert out["status"] == "OK"
    assert ctx["z"] == 5.0
    assert ctx["ok"] is True
