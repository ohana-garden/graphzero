import random

from agents.evolve_graph import GraphEvolver
from core.falkor_schema import FalkorGraph
from core.validity import Certificate, CertificateClass, Provenance, ProvenanceType


def test_graph_evolver_spills_offline():
    fg = FalkorGraph(host="127.0.0.1", port=6380, graph_name="test", spill_max_size=100)
    fg._graph = None  # offline

    evolver = GraphEvolver("agent::x", rng=random.Random(0))
    mut = evolver.propose_mutation()
    cert = Certificate(
        cclass=CertificateClass.C,
        provenance=Provenance(ProvenanceType.SYSTEM, by="agent::x"),
    )
    n = evolver.apply(fg, mut, certificate=cert)

    assert n == len(mut.cypher_ops)
    assert fg.spill_queue_size == len(mut.cypher_ops)
