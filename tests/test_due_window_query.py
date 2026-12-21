from datetime import datetime, timedelta, timezone

from opendevmate import service


def test_due_window_decodes_only_candidates(monkeypatch):
    store = service.Store()
    project = store.create_project("Planning", "Task planner")["id"]
    today = datetime.now(timezone.utc).date()
    for day in (-30, -1, 0, 2, 3, 30):
        store.create_task(project, str(day), "", due_date=(today + timedelta(days=day)).isoformat())
    store.create_task(project, "no due date", "")
    decoded = []
    present = service._present_task
    def recording(row):
        decoded.append(row["title"])
        return present(row)
    monkeypatch.setattr(service, "_present_task", recording)
    assert {task["title"] for task in store.list_tasks(project, due_within=2)} == {"0", "2"}
    assert sorted(decoded) == ["0", "2"]
