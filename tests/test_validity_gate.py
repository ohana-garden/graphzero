from core.validity import (
    Certificate,
    CertificateClass,
    Mutation,
    Provenance,
    ProvenanceType,
    validate_mutation,
)


def test_validity_requires_C_for_agent_topology_mutation():
    m = Mutation(
        description="mutate_agent",
        cypher="MATCH (a:Agent {id:$id}) SET a.name='x' RETURN a",
        params={"id": "agent::x"},
        provenance=Provenance(ProvenanceType.INFERENCE, by="agent::x"),
        declared_labels_touched=("Agent",),
    )

    ok, reason, req = validate_mutation(m, certificate=None)
    assert not ok
    assert req == CertificateClass.C
    assert "missing_certificate" in reason


def test_validity_system_certificate_bypasses_witness():
    m = Mutation(
        description="mutate_agent",
        cypher="MATCH (a:Agent {id:$id}) SET a.name='x' RETURN a",
        params={"id": "agent::x"},
        provenance=Provenance(ProvenanceType.INFERENCE, by="agent::x"),
        declared_labels_touched=("Agent",),
    )
    cert = Certificate(
        cclass=CertificateClass.C,
        provenance=Provenance(ProvenanceType.SYSTEM, by="agent::x"),
    )
    ok, reason, req = validate_mutation(m, certificate=cert)
    assert ok
    assert req == CertificateClass.C
    assert "bypass" in reason
