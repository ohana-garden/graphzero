# GraphVM Opcodes

Graph Zero treats task behavior as graph data:

- `(:TaskKind {kind})-[:HAS_OP]->(:Op {order, op, args_json})`

The runtime keeps a small, fixed interpreter (`agents/graph_vm.py`).

This file documents the opcode *surface area* that can be authored in the graph.

## Value references

Opcode arguments can reference runtime context via strings:

- `$ctx.<path>`: read from the task execution context (supports dotted paths)
- `$params.<key>`: read from the task's declared params
- `$vars.<key>`: read from task-local variables set by `set_var`

## Opcodes

### `set`
Set a value in the shared context.

Args:
- `key`: string
- `value`: any (may be `$ctx.*`, `$params.*`, `$vars.*`)

### `set_var`
Set a task-local variable.

Args:
- `key`: string
- `value`: any

### `uuid`
Generate a UUID.

Args:
- `key` (optional): string (default `uuid`)

### `now_ms`
Store current epoch milliseconds.

Args:
- `key` (optional): string (default `now_ms`)

### `math`
Compute a simple numeric function.

Args:
- `fn`: `add|sub|mul|div|clamp`
- `a`: value
- `b`: value (optional for clamp)
- `key`: output key
- `lo`, `hi`: clamp bounds (for `clamp`)

### `if`
Conditional execution of inline ops.

Args:
- `cond`: object `{op, a, b}` or `{op:"exists", value:...}`
  - `op`: `exists|eq|ne|gt|gte|lt|lte|in`
- `then`: list of `{op, args}`
- `else`: list of `{op, args}`

### `require`
Veto (raise) if condition is false.

Args:
- `cond`: either a truthy value or a condition object like `if.cond`
- `message` (optional): string

### `call_task`
Invoke another TaskKind program as a subroutine.

Args:
- `kind`: TaskKind name
- `params` (optional): map of params for the subcall
- `store` (optional): store the subcall output in `ctx[store]`

### `graph_query`
Run a **read-only** Cypher query.

Args:
- `cypher`: string
- `params` (optional): map
- `key`: store results under this key
- `mode`: `all|first`

### `make_proposal`
Create a `core.kuleana.Proposal` in `ctx.proposal`.

This is the object witnesses sign.

Args:
- `source_id`, `dest_id`, `resource`, `quantity`, `urgency`, `proposed_by`, `action`

### `sign_witness`
Sign `ctx.proposal` and store `ctx.certificate`.

Args:
- `witness_id`
- `class`: `A|B|C`
- `witness_role`

### `emit_mutation_template`
Emit a `Mutation` object without applying it.

This is the recommended pathway: the DAG executor applies mutations through the One Gate.

Args:
- `cypher`: string
- `params`: map
- `declared_labels_touched`: list of labels

### `apply_mutation`
Apply a mutation immediately through the One Gate.

Use sparingly; the normal pattern is `emit_mutation_template` + executor apply.

Args:
- `cypher`: string
- `params`: map
- `declared_labels_touched`: list
- `key` (optional): store apply result under this context key
