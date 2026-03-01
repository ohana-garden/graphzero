"""Tests for core/temporal_ledger.py — In-memory append-only ledger + Graphiti."""

from core.temporal_ledger import EntryBuffer, LedgerEntry, TemporalLedger


def _make_ledger():
    """Create a TemporalLedger with intentionally unreachable Graphiti."""
    return TemporalLedger(
        falkor_host="127.0.0.1",
        falkor_port=19999,  # unreachable
        group_id="test",
    )


def test_append_and_retrieve():
    ledger = _make_ledger()
    entry = ledger.append(LedgerEntry(
        entry_type="transfer",
        source_node="garden-001",
        target_node="harbor-001",
        action="route_supply",
        resource="kalo",
        quantity=25.0,
        hana_cost=3.5,
    ))
    assert entry is not None
    assert entry.seq > 0
    assert entry.entry_hash != ""
    ledger.close()


def test_hash_chain_integrity():
    ledger = _make_ledger()
    for i in range(5):
        ledger.append(LedgerEntry(
            entry_type="state_change",
            source_node=f"node-{i}",
            action=f"action_{i}",
        ))
    valid, checked, err = ledger.verify_chain()
    assert valid, f"Chain broken: {err}"
    assert checked == 5
    ledger.close()


def test_append_only():
    """Entries cannot be updated or deleted via the API."""
    ledger = _make_ledger()
    ledger.append(LedgerEntry(
        entry_type="test",
        source_node="x",
        action="test",
    ))
    assert not hasattr(ledger, "update")
    assert not hasattr(ledger, "delete")
    ledger.close()


def test_query_by_node():
    ledger = _make_ledger()
    ledger.append(LedgerEntry(
        entry_type="transfer",
        source_node="garden-001",
        action="send",
    ))
    ledger.append(LedgerEntry(
        entry_type="transfer",
        source_node="boat-001",
        action="receive",
    ))
    results = ledger.query_by_node("garden-001")
    assert len(results) == 1
    assert results[0].source_node == "garden-001"
    ledger.close()


def test_tail():
    ledger = _make_ledger()
    for i in range(10):
        ledger.append(LedgerEntry(
            entry_type="test",
            source_node=f"n{i}",
            action=f"a{i}",
        ))
    tail = ledger.tail(3)
    assert len(tail) == 3
    assert tail[0].seq < tail[-1].seq
    ledger.close()


def test_count():
    ledger = _make_ledger()
    assert ledger.count() == 0
    ledger.append(LedgerEntry(entry_type="t", source_node="x", action="a"))
    ledger.append(LedgerEntry(entry_type="t", source_node="y", action="b"))
    assert ledger.count() == 2
    ledger.close()


def test_always_connected():
    """Ledger is always 'connected' because the in-memory buffer is always available."""
    ledger = _make_ledger()
    assert ledger.connected is True
    ledger.close()


def test_entry_buffer_verify_chain():
    """EntryBuffer maintains a valid hash chain."""
    buf = EntryBuffer(max_size=100)
    for i in range(10):
        buf.append(LedgerEntry(
            entry_type="test",
            source_node=f"n{i}",
            action=f"a{i}",
        ))
    valid, count, err = buf.verify_chain()
    assert valid, f"Chain broken at entry {count}: {err}"
    assert count == 10


def test_entry_buffer_unsynced_tracking():
    """Entries marked as unsynced can be popped and requeued."""
    buf = EntryBuffer(max_size=100)
    buf.append(LedgerEntry(entry_type="t", source_node="x", action="a"), synced=False)
    buf.append(LedgerEntry(entry_type="t", source_node="y", action="b"), synced=True)
    buf.append(LedgerEntry(entry_type="t", source_node="z", action="c"), synced=False)

    assert buf.unsynced_count == 2
    batch = buf.pop_unsynced(10)
    assert len(batch) == 2
    assert buf.unsynced_count == 0

    buf.requeue_unsynced(batch)
    assert buf.unsynced_count == 2


def test_query_by_type():
    ledger = _make_ledger()
    ledger.append(LedgerEntry(entry_type="transfer", source_node="x", action="a"))
    ledger.append(LedgerEntry(entry_type="witness", source_node="y", action="b"))
    ledger.append(LedgerEntry(entry_type="transfer", source_node="z", action="c"))

    results = ledger.query_by_type("transfer")
    assert len(results) == 2
    ledger.close()
