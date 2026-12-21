from opendevmate import service


def test_status_and_visibility_filter_before_decoding(monkeypatch):
    store = service.Store()
    project = store.create_project("Demo", "Demo project")["id"]
    live = store.create_task(project, "live", "")["id"]
    ready = store.create_task(project, "ready", "")["id"]
    removed = store.create_task(project, "removed", "")["id"]
    store.transition(ready, "ready")
    store.delete_task(removed)
    decoded = []
    present = service._present_task

    def record(row):
        decoded.append(row["id"])
        return present(row)

    monkeypatch.setattr(service, "_present_task", record)
    assert [t["id"] for t in store.list_tasks(project, status="draft")] == [live]
    assert decoded == [live]
    decoded.clear()
    assert {t["id"] for t in store.list_tasks(project, status="draft", include_deleted=True)} == {live, removed}
    assert set(decoded) == {live, removed}
