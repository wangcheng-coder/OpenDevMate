from opendevmate import service


def test_dashboard_summarizes_visible_rows_without_decoding_task_payloads(monkeypatch):
    store = service.Store()
    live = store.create_project("Active", "active project")["id"]
    archived = store.create_project("Archive", "archived project")["id"]
    for name, priority in [("first", "high"), ("later", "low")]:
        item = store.create_task(live, name, "", priority=priority)
        store.conn.execute("UPDATE tasks SET status='blocked',block_reason=? WHERE id=?", (name, item["id"]))
    store.create_task(live, "draft", "", tags=["one", "two"])
    hidden = store.create_task(live, "deleted", "")
    store.delete_task(hidden["id"])
    store.create_task(archived, "hidden project", "")
    store.archive_project(archived)

    def no_decode(row):
        raise AssertionError("dashboard should not decode tags or unrelated task fields")

    monkeypatch.setattr(service, "_present_task", no_decode)
    result = store.dashboard()
    assert result["project_count"] == 1
    assert result["task_count"] == 3
    assert result["tasks_by_status"]["draft"] == 1
    assert result["tasks_by_status"]["blocked"] == 2
    assert [(r["title"], r["reason"]) for r in result["blocked_tasks"]] == [("first", "first"), ("later", "later")]
