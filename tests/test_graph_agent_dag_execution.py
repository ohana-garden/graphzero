from agents.graph_agent import GraphAgentRuntime
from agents.topology import DAGExecutor
from core.agent_schema import GraphAgentDef, TaskTemplateDef
from core.falkor_schema import FalkorGraph
from core.kuleana import SigningKey, Role


def test_graph_agent_compiles_task_templates_into_dag_and_executes_offline_without_veto():
    """Graph-defined task templates should compile into a DAG.

    When FalkorDB is offline, authorized mutations should spill and must not
    cause DAG veto (rejection is only for failing the One Gate).
    """

    agent = GraphAgentDef(
        id="agent::n1",
        name="n1",
        role="garden",
        task_templates=[
            TaskTemplateDef(id="t1", task_type="propose_transfer", params={"resource": "food", "quantity": 5}),
            TaskTemplateDef(id="t2", task_type="verify_witness", params={"certificate_class": "B", "witness_role": Role.MAHIAI.value}, depends_on=["t1"]),
            TaskTemplateDef(id="t3", task_type="execute_transfer", params={"requires_certificate": True}, depends_on=["t2"]),
            TaskTemplateDef(id="t4", task_type="log_episode", params={}, depends_on=["t3"]),
        ],
    )

    rt = GraphAgentRuntime(agent_id=agent.id)
    compiler = __import__("agents.topology", fromlist=["TopologyCompiler"]).TopologyCompiler()
    dag = rt.compile_plan(agent, compiler, context={"node_id": "n1", "source_id": "a", "target_id": "b"})

    assert len(dag.nodes) == 4

    # Offline falkor graph: mutations should spill but not veto.
    fg = FalkorGraph(host="127.0.0.1", port=6380, graph_name="test", spill_max_size=100)
    fg._graph = None  # offline

    # Provide witness signing key so verify_witness can build a certificate.
    sk = SigningKey(secret=b"x" * 32, signer_id="w1", role=Role.MAHIAI)
    dag.context.update(
        {
            "witness_signing_key": sk,
            "witness_id": "w1",
            "witness_role": Role.MAHIAI.value,
        }
    )

    ex = DAGExecutor(falkor_graph=fg)
    out = ex.execute(dag)

    # All tasks should complete (not veto) and one mutation should spill.
    assert out.is_complete
    assert fg.spill_queue_size >= 1
