# Agents defined by topology (Graph Zero v4+)

This codebase treats **agents as rooted subgraphs**, not Python classes.

If you delete `agents/*.py` (except execution utilities), the *agent still exists*.
Its identity, skills, constraints, and goals live in FalkorDB as a connected
topology.

## Why topology matters

In ordinary systems, "agent" means:

1. a Python object with methods, or
2. a prompt + tools + policy glued together by code.

Graph Zero is aiming for something stronger:

*An agent should be inspectable, auditable, forkable, and evolvable as data.*

Topology gives you this:

- You can point to the exact nodes/edges that constitute the agent.
- You can diff two agents as graph diffs.
- You can evolve agents by graph mutation (and replay/rollback those mutations).
- You can apply validity predicates/certificates to mutations.

## The agent subgraph

The minimal agent shape is:

```
(:Agent {id, name, role, schema_version})
  -[:HAS_CAPABILITY]->(:Capability {id, kind, params})
  -[:BOUND_BY]->(:Constraint {id, kind, params})
  -[:PURSUES]->(:Objective {id, kind, weight, params})
  -[:EMITS_TEMPLATE]->(:PlanTemplate {id, kind})
        -[:HAS_TASK_TEMPLATE]->(:TaskTemplate {id, task_type, params, depends_on})
```

**Interpretation**

- `Agent` is the *root* (the anchor ID you pass around).
- `Capability` nodes declare *what this agent is allowed/able to do*.
- `Constraint` nodes declare *what is forbidden* (hard veto).
- `Objective` nodes declare *what is optimized* (soft preferences / weights).
- `PlanTemplate` + `TaskTemplate` declare a *default execution topology*.

This is the agent's "body". A runtime only *binds* known kinds to execution.

## Seeding

On node boot, Graph Zero seeds a default agent with id:

```
agent::<node_id>
```

This is idempotent Cypher produced by `core/agent_schema.py`.

## Execution: from topology -> DAG

The runtime path is:

1. load the agent subgraph (`CYTHER_LOAD_AGENT`)
2. materialize it as `GraphAgentDef`
3. compile it to an executable `DAGTopology`
4. execute via `DAGExecutor`

At this stage (v4), compilation uses capability kinds as the primary switch.
Example:

- if the agent has capability `balance_supply`, compile a `compile_resource_route(...)` DAG

This is deliberate: **capability nodes select compilers**; compilers produce
TaskNodes with real executors.

## Evolution: mutate topology, not code

The `agents/evolve_graph.py` evolver emits Cypher mutations such as:

- add a new `Capability` edge
- tune an `Objective.weight`

This keeps evolution in the same medium as audit + validity.

## What is still intentionally "thin" (v4)

Some things are present as scaffolding but not fully exploited yet:

- TaskTemplate DAG skeletons are loaded but not yet the dominant compiler path.
- Objective weighting is stored but not yet driving multi-objective optimization.

The important inversion is already in place:

> the graph defines what the agent is; python only executes declared kinds.
