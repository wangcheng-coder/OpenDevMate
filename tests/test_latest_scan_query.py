from opendevmate import service


def test_latest_scan_uses_project_time_index_and_breaks_ties_by_insertion(monkeypatch):
    store = service.Store()
    project = store.create_project("current", "scan history")["id"]
    other = store.create_project("other", "unrelated history")["id"]
    assert store.latest_scan(project) is None
    monkeypatch.setattr(service, "_now", lambda: "2026-01-01T00:00:00+00:00")
    store.save_scan(project, {"version": 1})
    latest = store.save_scan(project, {"version": 2})
    store.save_scan(other, {"version": 99})
    statements = []
    store.conn.set_trace_callback(statements.append)
    result = store.latest_scan(project)
    store.conn.set_trace_callback(None)
    assert result["id"] == latest["id"]
    assert result["payload"] == {"version": 2}
    query, = statements
    plan = " ".join(row[3] for row in store.conn.execute("EXPLAIN QUERY PLAN " + query))
    assert "idx_scans_project_time" in plan
    assert "TEMP B-TREE" not in plan
