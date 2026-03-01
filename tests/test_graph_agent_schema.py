from core.agent_schema import cypher_seed_default_agent
from core.falkor_schema import FalkorGraph
from core.validity import Mutation, Provenance, ProvenanceType


def test_seed_agent_spills_offline():
    fg = FalkorGraph(host="127.0.0.1", port=6380, graph_name="test", spill_max_size=100)
    # Force offline
    fg._graph = None

    ops = cypher_seed_default_agent("agent::x", "Agent X", "garden")
    for cypher, params in ops:
        m = Mutation(
            description="seed_default_agent",
            cypher=cypher,
            params=params,
            provenance=Provenance(ProvenanceType.SYSTEM, by="test"),
            declared_labels_touched=("Agent",),
        )
        fg.apply_mutation(m, certificate=None)

    assert fg.spill_queue_size == len(ops)
