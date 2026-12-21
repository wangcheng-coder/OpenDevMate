import pytest

from opendevmate.service import DomainError, Store


def test_cycle_validation_reads_a_dependency_chain_in_one_query():
    store = Store(":memory:")
    project = store.create_project("Example", "Dependency graph")
    nodes = [store.create_task(project["id"], f"Task {i}", "")["id"] for i in range(24)]
    for parent, child in zip(nodes, nodes[1:]):
        store.add_dependency(parent, child)
    statements = []
    store.conn.set_trace_callback(statements.append)
    try:
        with pytest.raises(DomainError):
            store.add_dependency(nodes[-1], nodes[0])
    finally:
        store.conn.set_trace_callback(None)
    queries = [q for q in statements if "task_dependencies" in q.lower()]
    assert len(queries) <= 2  # Existing edge list plus one reachability query.
    assert store.list_dependencies(nodes[-1]) == []
