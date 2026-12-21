import pytest
from fastapi.testclient import TestClient

from opendevmate.api import create_app
from opendevmate.service import Store


@pytest.mark.parametrize("same_project", [True, False])
def test_bulk_start_compares_paths_only_within_a_project(tmp_path, same_project):
    store = Store(":memory:")
    left = store.create_project("first", "demo")["id"]
    right = left if same_project else store.create_project("second", "demo")["id"]
    ids = [store.create_task(project, "edit", "")["id"] for project in (left, right)]
    for task_id in ids:
        store.set_contract(task_id, ["check"], ["src/model.py"])
        store.transition(task_id, "ready")

    client = TestClient(create_app(store, tmp_path))
    result = client.post("/api/tasks/bulk-transition", json={"task_ids": ids, "status": "running"})

    assert result.status_code == (400 if same_project else 200)
    assert [store.get_task(t)["status"] for t in ids] == ["ready" if same_project else "running"] * 2