import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opendevmate.api import create_app
from opendevmate.service import DomainError, Store, scan_directory


def test_task_flow_review_and_dashboard(tmp_path: Path):
    store = Store(str(tmp_path / "app.sqlite3"))
    project = store.create_project("demo", "管理一个示例仓库", "https://example.com/demo")
    store.add_knowledge(project["id"], "constraint", "不改无关模块", "只改任务点名的目录", "docs/decisions/0001")
    task = store.create_task(project["id"], "补扫描", "统计语言和顶层目录")
    children = store.split_task(task["id"], ["识别语言", "拒绝工作区外路径"])
    assert len(children) == 2
    assert children[0]["parent_id"] == task["id"]
    with pytest.raises(DomainError):
        store.transition(task["id"], "accepted")
    store.transition(task["id"], "ready")
    store.transition(task["id"], "running")
    execution = store.add_execution(task["id"], "recorded", "本地扫描完成")
    assert "不改无关模块" in execution["instruction"]
    store.add_diff(task["id"], "新增扫描", ["src/opendevmate/service.py"])
    store.add_test_run(task["id"], 3, 0, "pytest 通过")
    store.transition(task["id"], "review")
    with pytest.raises(DomainError):
        store.add_review(task["id"], "还有高风险", "high", True)
    with pytest.raises(DomainError):
        store.add_review(task["id"], "子任务还没完成", "low", True)
    for child in children:
        store.transition(child["id"], "ready")
        store.transition(child["id"], "running")
        store.transition(child["id"], "review")
        store.add_review(child["id"], "子任务完成", "low", True)
    store.add_review(task["id"], "范围正确，测试通过", "low", True)
    assert store.get_task(task["id"])["status"] == "accepted"
    board = store.dashboard()
    assert board["project_count"] == 1
    assert board["tasks_by_status"]["accepted"] == 3
    assert board["tasks_by_status"]["draft"] == 0


def test_scan_stays_inside_workspace(tmp_path: Path):
    base = tmp_path / "workspace"
    project = base / "sample"
    (project / "src").mkdir(parents=True)
    (project / "src" / "App.java").write_text("class App {}", encoding="utf-8")
    (project / ".git").mkdir()
    (project / ".git" / "config").write_text("secret", encoding="utf-8")
    report = scan_directory(project, base)
    assert report["languages"] == {"Java": 1}
    assert report["file_count"] == 1
    outside = tmp_path / "other"
    outside.mkdir()
    with pytest.raises(DomainError):
        scan_directory(outside, base)
    nested = tmp_path / "target" / "workspace" / "sample"
    (nested / "src").mkdir(parents=True)
    (nested / "src" / "App.java").write_text("class App {}", encoding="utf-8")
    (nested / "target").mkdir()
    (nested / "target" / "Gen.java").write_text("class Gen {}", encoding="utf-8")
    nested_report = scan_directory(nested, tmp_path / "target" / "workspace")
    assert nested_report["file_count"] == 1


def test_api_project_and_dashboard(tmp_path: Path):
    app = create_app(Store(":memory:"), tmp_path)
    client = TestClient(app)
    created = client.post("/api/projects", json={"name": "demo", "description": "说明"}).json()
    denied = client.post("/api/projects", json={"name": " ", "description": " "})
    assert denied.status_code == 400
    task = client.post(f"/api/projects/{created['id']}/tasks", json={"title": "第一项"}).json()
    moved = client.post(f"/api/tasks/{task['id']}/transition", json={"status": "ready"})
    assert moved.status_code == 200
    assert client.get("/api/dashboard").json()["task_count"] == 1
    page = client.get("/dashboard")
    assert page.status_code == 200
    assert "OpenDevMate" in page.text
    blocked = client.post(
        f"/api/tasks/{task['id']}/transition",
        json={"status": "blocked"},
    )
    assert blocked.status_code == 400
    with_reason = client.post(
        f"/api/tasks/{task['id']}/transition",
        json={"status": "blocked", "reason": "等待接口说明"},
    )
    assert with_reason.status_code == 200
    assert with_reason.json()["block_reason"] == "等待接口说明"
    board = client.get("/api/dashboard").json()
    assert board["blocked_tasks"][0]["reason"] == "等待接口说明"
    assert "等待接口说明" in client.get("/dashboard").text


def test_search_tasks_by_status_and_keyword():
    store = Store(":memory:")
    project = store.create_project("demo", "说明")
    other = store.create_project("other", "另一个项目")
    draft = store.create_task(project["id"], "补扫描", "统计语言")
    ready = store.create_task(project["id"], "Fix API", "覆盖搜索")
    store.transition(ready["id"], "ready")
    blocked = store.create_task(project["id"], "等待说明", "还没定")
    store.transition(blocked["id"], "blocked", "等待接口说明")
    store.create_task(other["id"], "补扫描", "别的项目里的同名任务")

    assert [task["id"] for task in store.list_tasks(project["id"], status="ready")] == [ready["id"]]
    assert [task["id"] for task in store.list_tasks(project["id"], keyword="扫描")] == [draft["id"]]
    assert [task["id"] for task in store.list_tasks(project["id"], status="blocked", keyword="接口")] == [blocked["id"]]
    assert [task["id"] for task in store.list_tasks(project["id"], keyword="api")] == [ready["id"]]
    assert store.list_tasks(project["id"], keyword="   ") == store.list_tasks(project["id"])
    with pytest.raises(DomainError):
        store.list_tasks(project["id"], status="done")


def test_api_task_search_filters_and_rejects_unknown_status(tmp_path: Path):
    app = create_app(Store(":memory:"), tmp_path)
    client = TestClient(app)
    created = client.post("/api/projects", json={"name": "demo", "description": "说明"}).json()
    first = client.post(
        f"/api/projects/{created['id']}/tasks",
        json={"title": "补扫描", "description": "统计语言"},
    ).json()
    second = client.post(
        f"/api/projects/{created['id']}/tasks",
        json={"title": "写测试", "description": "覆盖筛选"},
    ).json()
    assert client.post(f"/api/tasks/{second['id']}/transition", json={"status": "ready"}).status_code == 200
    found = client.get(f"/api/projects/{created['id']}/tasks", params={"status": "draft", "q": "扫描"})
    assert found.status_code == 200
    assert [item["id"] for item in found.json()] == [first["id"]]
    rejected = client.get(f"/api/projects/{created['id']}/tasks", params={"status": "done"})
    assert rejected.status_code == 400
    english = client.get(
        f"/api/projects/{created['id']}/tasks",
        params={"status": "done"},
        headers={"Accept-Language": "en"},
    )
    assert english.json()["detail"] == "Status must be draft, ready, running, review, blocked, or accepted"


def test_tasks_sort_by_priority_and_legacy_rows_default_medium(tmp_path: Path):
    store = Store(":memory:")
    project = store.create_project("demo", "说明")
    low = store.create_task(project["id"], "低", "后做", priority="low")
    high = store.create_task(project["id"], "高", "先做", priority="high")
    medium = store.create_task(project["id"], "中", "接着做")
    again = store.create_task(project["id"], "又一个高", "同样先做", priority=" HIGH ")
    assert [task["id"] for task in store.list_tasks(project["id"])] == [
        high["id"],
        again["id"],
        medium["id"],
        low["id"],
    ]
    assert again["priority"] == "high"
    assert medium["priority"] == "medium"
    matched = store.list_tasks(project["id"], status="draft", keyword="先做")
    assert [task["id"] for task in matched] == [high["id"], again["id"]]
    with pytest.raises(DomainError):
        store.create_task(project["id"], "坏", "不行", priority="urgent")

    legacy = tmp_path / "legacy.sqlite3"
    conn = sqlite3.connect(legacy)
    conn.executescript(
        """
        CREATE TABLE projects (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL,
          repo_url TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE tasks (
          id TEXT PRIMARY KEY, project_id TEXT NOT NULL, parent_id TEXT,
          title TEXT NOT NULL, description TEXT NOT NULL, status TEXT NOT NULL,
          created_at TEXT NOT NULL, block_reason TEXT NOT NULL DEFAULT ''
        );
        """
    )
    conn.execute(
        "INSERT INTO projects VALUES (?,?,?,?,?)",
        ("p1", "old", "说明", "", "2020-01-01T00:00:00+00:00"),
    )
    conn.execute(
        "INSERT INTO tasks (id,project_id,parent_id,title,description,status,created_at) VALUES (?,?,?,?,?,?,?)",
        ("t1", "p1", None, "旧任务", "", "draft", "2020-01-01T00:00:00+00:00"),
    )
    conn.commit()
    conn.close()
    upgraded = Store(str(legacy))
    assert upgraded.get_task("t1")["priority"] == "medium"
    fresh = upgraded.create_task("p1", "新的高优先级", "", priority="high")
    assert [item["id"] for item in upgraded.list_tasks("p1")] == [fresh["id"], "t1"]


def test_api_task_priority_sorts_and_rejects_unknown(tmp_path: Path):
    app = create_app(Store(":memory:"), tmp_path)
    client = TestClient(app)
    created = client.post("/api/projects", json={"name": "demo", "description": "说明"}).json()
    client.post(f"/api/projects/{created['id']}/tasks", json={"title": "低", "priority": "low"})
    client.post(f"/api/projects/{created['id']}/tasks", json={"title": "高", "priority": "high"})
    listed = client.get(f"/api/projects/{created['id']}/tasks")
    assert listed.status_code == 200
    assert [item["title"] for item in listed.json()] == ["高", "低"]
    assert [item["priority"] for item in listed.json()] == ["high", "low"]
    rejected = client.post(
        f"/api/projects/{created['id']}/tasks",
        json={"title": "坏", "priority": "urgent"},
    )
    assert rejected.status_code == 400
    english = client.post(
        f"/api/projects/{created['id']}/tasks",
        json={"title": "坏", "priority": "urgent"},
        headers={"Accept-Language": "en"},
    )
    assert english.json()["detail"] == "Priority must be low, medium, or high"


def test_due_date_overdue_filter_skips_accepted_and_undated_tasks():
    store = Store(":memory:")
    project = store.create_project("demo", "说明")
    today = datetime.now(timezone.utc).date()
    past = (today - timedelta(days=2)).isoformat()
    future = (today + timedelta(days=2)).isoformat()
    late_low = store.create_task(project["id"], "低且过期", "补文档", priority="low", due_date=f" {past} ")
    late_high = store.create_task(project["id"], "高且过期", "先处理", priority="high", due_date=past)
    store.create_task(project["id"], "还没到", "以后做", due_date=future)
    store.create_task(project["id"], "今天到期", "今天还不算过期", due_date=today.isoformat())
    store.create_task(project["id"], "没有日期", "不参与过期筛选")
    done = store.create_task(project["id"], "已经验收", "过期但已完成", priority="high", due_date=past)
    store.transition(done["id"], "ready")
    store.transition(done["id"], "running")
    store.transition(done["id"], "review")
    store.add_review(done["id"], "完成", "low", True)
    assert late_low["due_date"] == past
    assert store.create_task(project["id"], "空白日期", "", due_date="  ")["due_date"] is None
    overdue = store.list_tasks(project["id"], overdue=True)
    assert [task["id"] for task in overdue] == [late_high["id"], late_low["id"]]
    narrowed = store.list_tasks(project["id"], status="draft", keyword="补文档", overdue=True)
    assert [task["id"] for task in narrowed] == [late_low["id"]]
    with pytest.raises(DomainError):
        store.create_task(project["id"], "坏日期", "", due_date="2020-02-31")
    with pytest.raises(DomainError):
        store.create_task(project["id"], "坏格式", "", due_date="2020/01/01")


def test_legacy_tasks_have_no_due_date(tmp_path: Path):
    legacy = tmp_path / "legacy-due.sqlite3"
    conn = sqlite3.connect(legacy)
    conn.executescript(
        """
        CREATE TABLE projects (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL,
          repo_url TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE tasks (
          id TEXT PRIMARY KEY, project_id TEXT NOT NULL, parent_id TEXT,
          title TEXT NOT NULL, description TEXT NOT NULL, status TEXT NOT NULL,
          created_at TEXT NOT NULL, block_reason TEXT NOT NULL DEFAULT '',
          priority TEXT NOT NULL DEFAULT 'medium'
        );
        """
    )
    conn.execute(
        "INSERT INTO projects VALUES (?,?,?,?,?)",
        ("p1", "old", "说明", "", "2020-01-01T00:00:00+00:00"),
    )
    conn.execute(
        "INSERT INTO tasks (id,project_id,parent_id,title,description,status,created_at,priority) VALUES (?,?,?,?,?,?,?,?)",
        ("t1", "p1", None, "旧任务", "", "draft", "2020-01-01T00:00:00+00:00", "high"),
    )
    conn.commit()
    conn.close()
    upgraded = Store(str(legacy))
    assert upgraded.get_task("t1")["due_date"] is None
    assert upgraded.list_tasks("p1", overdue=True) == []


def test_api_due_date_and_overdue_filter(tmp_path: Path):
    app = create_app(Store(":memory:"), tmp_path)
    client = TestClient(app)
    created = client.post("/api/projects", json={"name": "demo", "description": "说明"}).json()
    past = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
    client.post(
        f"/api/projects/{created['id']}/tasks",
        json={"title": "过期", "priority": "high", "due_date": past},
    )
    client.post(f"/api/projects/{created['id']}/tasks", json={"title": "无日期", "priority": "low"})
    listed = client.get(f"/api/projects/{created['id']}/tasks", params={"overdue": "true"})
    assert listed.status_code == 200
    assert [item["title"] for item in listed.json()] == ["过期"]
    assert listed.json()[0]["due_date"] == past
    rejected = client.post(
        f"/api/projects/{created['id']}/tasks",
        json={"title": "坏", "due_date": "明天"},
    )
    assert rejected.status_code == 400
    english = client.post(
        f"/api/projects/{created['id']}/tasks",
        json={"title": "坏", "due_date": "明天"},
        headers={"Accept-Language": "en"},
    )
    assert english.json()["detail"] == "Due date must be YYYY-MM-DD"


def test_task_tags_are_normalized_and_filter_with_priority():
    store = Store(":memory:")
    project = store.create_project("demo", "说明")
    bug = store.create_task(project["id"], "修缺陷", "空指针", priority="low", tags=[" Bug ", "api", "bug"])
    docs = store.create_task(project["id"], "补文档", "", tags=["docs", "缺陷"])
    plain = store.create_task(project["id"], "无标签", "")
    high = store.create_task(project["id"], "先看接口", "同样的标签", priority="high", tags=["Bug"])
    assert bug["tags"] == ["bug", "api"]
    assert docs["tags"] == ["docs", "缺陷"]
    assert plain["tags"] == []
    assert [task["id"] for task in store.list_tasks(project["id"], tag=" bug ")] == [high["id"], bug["id"]]
    narrowed = store.list_tasks(project["id"], status="draft", keyword="空指针", tag="api")
    assert [task["id"] for task in narrowed] == [bug["id"]]
    assert [task["id"] for task in store.list_tasks(project["id"], keyword="docs")] == [docs["id"]]
    assert [task["id"] for task in store.list_tasks(project["id"], keyword="缺陷")] == [docs["id"], bug["id"]]
    assert store.list_tasks(project["id"], tag="   ") == store.list_tasks(project["id"])
    with pytest.raises(DomainError):
        store.create_task(project["id"], "坏", "", tags=["bad tag"])
    with pytest.raises(DomainError):
        store.create_task(project["id"], "空", "", tags=["bug", " "])
    with pytest.raises(DomainError):
        store.create_task(project["id"], "多", "", tags=[f"t{index}" for index in range(9)])
    with pytest.raises(DomainError):
        store.create_task(project["id"], "不是列表", "", tags="bug")
    with pytest.raises(DomainError):
        store.list_tasks(project["id"], tag="bad tag")
    assert len(store.create_task(project["id"], "刚好八个", "", tags=[f"t{index}" for index in range(8)])["tags"]) == 8


def test_legacy_tasks_have_no_tags(tmp_path: Path):
    legacy = tmp_path / "legacy-tags.sqlite3"
    conn = sqlite3.connect(legacy)
    conn.executescript(
        """
        CREATE TABLE projects (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL,
          repo_url TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE tasks (
          id TEXT PRIMARY KEY, project_id TEXT NOT NULL, parent_id TEXT,
          title TEXT NOT NULL, description TEXT NOT NULL, status TEXT NOT NULL,
          created_at TEXT NOT NULL, block_reason TEXT NOT NULL DEFAULT '',
          priority TEXT NOT NULL DEFAULT 'medium', due_date TEXT
        );
        """
    )
    conn.execute(
        "INSERT INTO projects VALUES (?,?,?,?,?)",
        ("p1", "old", "说明", "", "2020-01-01T00:00:00+00:00"),
    )
    conn.execute(
        "INSERT INTO tasks (id,project_id,parent_id,title,description,status,created_at,priority) VALUES (?,?,?,?,?,?,?,?)",
        ("t1", "p1", None, "旧任务", "", "draft", "2020-01-01T00:00:00+00:00", "high"),
    )
    conn.commit()
    conn.close()
    upgraded = Store(str(legacy))
    assert upgraded.get_task("t1")["tags"] == []
    assert upgraded.list_tasks("p1", tag="bug") == []
    fresh = upgraded.create_task("p1", "新的", "", tags=["Bug"])
    assert fresh["tags"] == ["bug"]
    assert [item["id"] for item in upgraded.list_tasks("p1", tag="bug")] == [fresh["id"]]


def test_api_task_tags_filter_and_reject_invalid(tmp_path: Path):
    app = create_app(Store(":memory:"), tmp_path)
    client = TestClient(app)
    created = client.post("/api/projects", json={"name": "demo", "description": "说明"}).json()
    client.post(
        f"/api/projects/{created['id']}/tasks",
        json={"title": "低", "priority": "low", "tags": ["bug", "Bug"]},
    )
    client.post(
        f"/api/projects/{created['id']}/tasks",
        json={"title": "高", "priority": "high", "tags": ["api"]},
    )
    listed = client.get(f"/api/projects/{created['id']}/tasks", params={"tag": "bug"})
    assert listed.status_code == 200
    assert [item["title"] for item in listed.json()] == ["低"]
    assert listed.json()[0]["tags"] == ["bug"]
    rejected = client.post(
        f"/api/projects/{created['id']}/tasks",
        json={"title": "坏", "tags": ["bad tag"]},
    )
    assert rejected.status_code == 400
    english = client.post(
        f"/api/projects/{created['id']}/tasks",
        json={"title": "坏", "tags": ["bad tag"]},
        headers={"Accept-Language": "en"},
    )
    assert english.json()["detail"] == "A tag must be 1 to 32 letters, digits, underscores, or hyphens"


def test_task_assignee_filter_is_case_insensitive_and_keeps_priority_order():
    store = Store(":memory:")
    project = store.create_project("demo", "说明")
    low = store.create_task(project["id"], "低", "后做", priority="low", assignee=" WangCheng ")
    high = store.create_task(project["id"], "高", "先做", priority="high", assignee="wangcheng")
    other = store.create_task(project["id"], "别人", "不匹配", assignee="li.si")
    plain = store.create_task(project["id"], "没人", "")
    assert low["assignee"] == "WangCheng"
    assert plain["assignee"] == ""
    assert store.create_task(project["id"], "空白", "", assignee="  ")["assignee"] == ""
    matched = store.list_tasks(project["id"], assignee=" wangcheng ")
    assert [task["id"] for task in matched] == [high["id"], low["id"]]
    narrowed = store.list_tasks(project["id"], status="draft", keyword="先做", assignee="WangCheng")
    assert [task["id"] for task in narrowed] == [high["id"]]
    assert [task["id"] for task in store.list_tasks(project["id"], keyword="li.si")] == [other["id"]]
    assert store.list_tasks(project["id"], assignee="   ") == store.list_tasks(project["id"])
    with pytest.raises(DomainError):
        store.create_task(project["id"], "坏", "", assignee="bad name")
    with pytest.raises(DomainError):
        store.create_task(project["id"], "太长", "", assignee="a" * 65)
    with pytest.raises(DomainError):
        store.list_tasks(project["id"], assignee="bad name")


def test_legacy_tasks_have_no_assignee(tmp_path: Path):
    legacy = tmp_path / "legacy-assignee.sqlite3"
    conn = sqlite3.connect(legacy)
    conn.executescript(
        """
        CREATE TABLE projects (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL,
          repo_url TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE tasks (
          id TEXT PRIMARY KEY, project_id TEXT NOT NULL, parent_id TEXT,
          title TEXT NOT NULL, description TEXT NOT NULL, status TEXT NOT NULL,
          created_at TEXT NOT NULL, block_reason TEXT NOT NULL DEFAULT '',
          priority TEXT NOT NULL DEFAULT 'medium', due_date TEXT,
          tags_json TEXT NOT NULL DEFAULT '[]'
        );
        """
    )
    conn.execute(
        "INSERT INTO projects VALUES (?,?,?,?,?)",
        ("p1", "old", "说明", "", "2020-01-01T00:00:00+00:00"),
    )
    conn.execute(
        "INSERT INTO tasks (id,project_id,parent_id,title,description,status,created_at,priority,tags_json) VALUES (?,?,?,?,?,?,?,?,?)",
        ("t1", "p1", None, "旧任务", "", "draft", "2020-01-01T00:00:00+00:00", "high", "[]"),
    )
    conn.commit()
    conn.close()
    upgraded = Store(str(legacy))
    assert upgraded.get_task("t1")["assignee"] == ""
    assert upgraded.list_tasks("p1", assignee="wangcheng") == []
    fresh = upgraded.create_task("p1", "新的", "", assignee="WangCheng")
    assert fresh["assignee"] == "WangCheng"
    assert [item["id"] for item in upgraded.list_tasks("p1", assignee="wangcheng")] == [fresh["id"]]


def test_api_task_assignee_filter_and_reject_invalid(tmp_path: Path):
    app = create_app(Store(":memory:"), tmp_path)
    client = TestClient(app)
    created = client.post("/api/projects", json={"name": "demo", "description": "说明"}).json()
    client.post(
        f"/api/projects/{created['id']}/tasks",
        json={"title": "低", "priority": "low", "assignee": "WangCheng"},
    )
    client.post(
        f"/api/projects/{created['id']}/tasks",
        json={"title": "高", "priority": "high", "assignee": "wangcheng"},
    )
    listed = client.get(f"/api/projects/{created['id']}/tasks", params={"assignee": "wangcheng"})
    assert listed.status_code == 200
    assert [item["title"] for item in listed.json()] == ["高", "低"]
    assert listed.json()[0]["assignee"] == "wangcheng"
    rejected = client.post(
        f"/api/projects/{created['id']}/tasks",
        json={"title": "坏", "assignee": "bad name"},
    )
    assert rejected.status_code == 400
    english = client.post(
        f"/api/projects/{created['id']}/tasks",
        json={"title": "坏", "assignee": "bad name"},
        headers={"Accept-Language": "en"},
    )
    assert english.json()["detail"] == "Assignee must be 1 to 64 letters, digits, underscores, dots, or hyphens"


def test_task_notes_keep_order_and_do_not_change_status():
    store = Store(":memory:")
    project = store.create_project("demo", "说明")
    task = store.create_task(project["id"], "补扫描", "统计语言")
    first = store.add_note(task["id"], "  先记下接口还没定  ", " WangCheng ")
    second = store.add_note(task["id"], "补了一条验收说明")
    assert first["author"] == "WangCheng"
    assert first["body"] == "先记下接口还没定"
    assert second["author"] == ""
    assert store.get_task(task["id"])["status"] == "draft"
    notes = store.list_notes(task["id"])
    assert [item["id"] for item in notes] == [first["id"], second["id"]]
    with pytest.raises(DomainError):
        store.add_note(task["id"], "   ")
    with pytest.raises(DomainError):
        store.add_note(task["id"], "字" * 501)
    with pytest.raises(DomainError):
        store.add_note(task["id"], "有内容", "bad name")
    with pytest.raises(DomainError):
        store.add_note("missing", "有内容")
    with pytest.raises(DomainError):
        store.list_notes("missing")
    assert len(store.add_note(task["id"], "字" * 500)["body"]) == 500


def test_api_task_notes_reject_empty_body(tmp_path: Path):
    app = create_app(Store(":memory:"), tmp_path)
    client = TestClient(app)
    created = client.post("/api/projects", json={"name": "demo", "description": "说明"}).json()
    task = client.post(f"/api/projects/{created['id']}/tasks", json={"title": "第一项"}).json()
    saved = client.post(f"/api/tasks/{task['id']}/notes", json={"body": " 先记一笔 ", "author": "li.si"})
    assert saved.status_code == 200
    assert saved.json()["body"] == "先记一笔"
    assert saved.json()["author"] == "li.si"
    listed = client.get(f"/api/tasks/{task['id']}/notes")
    assert listed.status_code == 200
    assert [item["body"] for item in listed.json()] == ["先记一笔"]
    rejected = client.post(f"/api/tasks/{task['id']}/notes", json={"body": "  "})
    assert rejected.status_code == 400
    english = client.post(
        f"/api/tasks/{task['id']}/notes",
        json={"body": "  "},
        headers={"Accept-Language": "en"},
    )
    assert english.json()["detail"] == "A note cannot be empty"
    missing = client.get("/api/tasks/missing/notes")
    assert missing.status_code == 400


def test_estimate_hours_are_rounded_to_two_decimals_and_optional():
    store = Store(":memory:")
    project = store.create_project("demo", "说明")
    short = store.create_task(project["id"], "短", "", estimate_hours=" 1.50 ")
    whole = store.create_task(project["id"], "整天", "", priority="high", estimate_hours=8)
    blank = store.create_task(project["id"], "没估", "", estimate_hours="  ")
    assert short["estimate_hours"] == 1.5
    assert whole["estimate_hours"] == 8
    assert blank["estimate_hours"] is None
    assert [task["id"] for task in store.list_tasks(project["id"])][0] == whole["id"]
    with pytest.raises(DomainError):
        store.create_task(project["id"], "零", "", estimate_hours=0)
    with pytest.raises(DomainError):
        store.create_task(project["id"], "负", "", estimate_hours=-1)
    with pytest.raises(DomainError):
        store.create_task(project["id"], "太大", "", estimate_hours=200.01)
    with pytest.raises(DomainError):
        store.create_task(project["id"], "小数", "", estimate_hours=1.239)
    with pytest.raises(DomainError):
        store.create_task(project["id"], "文字", "", estimate_hours="半天")
    with pytest.raises(DomainError):
        store.create_task(project["id"], "布尔", "", estimate_hours=True)
    assert store.create_task(project["id"], "边界", "", estimate_hours=200)["estimate_hours"] == 200


def test_legacy_tasks_have_no_estimate(tmp_path: Path):
    legacy = tmp_path / "legacy-estimate.sqlite3"
    conn = sqlite3.connect(legacy)
    conn.executescript(
        """
        CREATE TABLE projects (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL,
          repo_url TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE tasks (
          id TEXT PRIMARY KEY, project_id TEXT NOT NULL, parent_id TEXT,
          title TEXT NOT NULL, description TEXT NOT NULL, status TEXT NOT NULL,
          created_at TEXT NOT NULL, block_reason TEXT NOT NULL DEFAULT '',
          priority TEXT NOT NULL DEFAULT 'medium', due_date TEXT,
          tags_json TEXT NOT NULL DEFAULT '[]', assignee TEXT NOT NULL DEFAULT ''
        );
        """
    )
    conn.execute(
        "INSERT INTO projects VALUES (?,?,?,?,?)",
        ("p1", "old", "说明", "", "2020-01-01T00:00:00+00:00"),
    )
    conn.execute(
        "INSERT INTO tasks (id,project_id,parent_id,title,description,status,created_at,priority,assignee) VALUES (?,?,?,?,?,?,?,?,?)",
        ("t1", "p1", None, "旧任务", "", "draft", "2020-01-01T00:00:00+00:00", "low", ""),
    )
    conn.commit()
    conn.close()
    upgraded = Store(str(legacy))
    assert upgraded.get_task("t1")["estimate_hours"] is None
    fresh = upgraded.create_task("p1", "新的", "", estimate_hours=2.5)
    assert fresh["estimate_hours"] == 2.5


def test_api_estimate_hours_and_reject_invalid(tmp_path: Path):
    app = create_app(Store(":memory:"), tmp_path)
    client = TestClient(app)
    created = client.post("/api/projects", json={"name": "demo", "description": "说明"}).json()
    saved = client.post(
        f"/api/projects/{created['id']}/tasks",
        json={"title": "估过", "estimate_hours": 1.25},
    )
    assert saved.status_code == 200
    assert saved.json()["estimate_hours"] == 1.25
    listed = client.get(f"/api/projects/{created['id']}/tasks")
    assert listed.json()[0]["estimate_hours"] == 1.25
    rejected = client.post(
        f"/api/projects/{created['id']}/tasks",
        json={"title": "坏", "estimate_hours": 0},
    )
    assert rejected.status_code == 400
    english = client.post(
        f"/api/projects/{created['id']}/tasks",
        json={"title": "坏", "estimate_hours": -2},
        headers={"Accept-Language": "en"},
    )
    assert english.json()["detail"] == "Estimate hours must be a number greater than 0 and at most 200"


def test_watchers_keep_first_spelling_and_do_not_change_status():
    store = Store(":memory:")
    project = store.create_project("demo", "说明")
    task = store.create_task(project["id"], "第一项", "说明", priority="high")
    store.transition(task["id"], "ready")
    first = store.add_watcher(task["id"], " WangCheng ")
    second = store.add_watcher(task["id"], "li.si")
    assert first["name"] == "WangCheng"
    assert second["name"] == "li.si"
    assert store.get_task(task["id"])["status"] == "ready"
    assert [item["name"] for item in store.list_watchers(task["id"])] == ["WangCheng", "li.si"]
    with pytest.raises(DomainError):
        store.add_watcher(task["id"], "  ")
    with pytest.raises(DomainError):
        store.add_watcher(task["id"], "bad name")
    with pytest.raises(DomainError):
        store.add_watcher(task["id"], "a" * 65)
    with pytest.raises(DomainError):
        store.add_watcher(task["id"], "wangcheng")
    for index in range(6):
        store.add_watcher(task["id"], f"user{index}")
    assert len(store.list_watchers(task["id"])) == 8
    with pytest.raises(DomainError):
        store.add_watcher(task["id"], "ninth")
    with pytest.raises(DomainError):
        store.add_watcher("missing", "WangCheng")
    with pytest.raises(DomainError):
        store.list_watchers("missing")


def test_legacy_database_can_store_watchers(tmp_path: Path):
    legacy = tmp_path / "legacy-watchers.sqlite3"
    conn = sqlite3.connect(legacy)
    conn.executescript(
        """
        CREATE TABLE projects (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL,
          repo_url TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE tasks (
          id TEXT PRIMARY KEY, project_id TEXT NOT NULL, parent_id TEXT,
          title TEXT NOT NULL, description TEXT NOT NULL, status TEXT NOT NULL,
          created_at TEXT NOT NULL, block_reason TEXT NOT NULL DEFAULT '',
          priority TEXT NOT NULL DEFAULT 'medium', due_date TEXT,
          tags_json TEXT NOT NULL DEFAULT '[]', assignee TEXT NOT NULL DEFAULT '',
          estimate_hours REAL
        );
        """
    )
    conn.execute(
        "INSERT INTO projects VALUES (?,?,?,?,?)",
        ("p1", "old", "说明", "", "2020-01-01T00:00:00+00:00"),
    )
    conn.execute(
        "INSERT INTO tasks (id,project_id,parent_id,title,description,status,created_at,priority,assignee,estimate_hours) VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("t1", "p1", None, "旧任务", "", "draft", "2020-01-01T00:00:00+00:00", "low", "", None),
    )
    conn.commit()
    conn.close()
    upgraded = Store(str(legacy))
    saved = upgraded.add_watcher("t1", "WangCheng")
    assert saved["name"] == "WangCheng"
    assert upgraded.get_task("t1")["status"] == "draft"
    assert [item["name"] for item in upgraded.list_watchers("t1")] == ["WangCheng"]


def test_api_task_watchers_reject_empty_name(tmp_path: Path):
    app = create_app(Store(":memory:"), tmp_path)
    client = TestClient(app)
    created = client.post("/api/projects", json={"name": "demo", "description": "说明"}).json()
    task = client.post(f"/api/projects/{created['id']}/tasks", json={"title": "第一项"}).json()
    saved = client.post(f"/api/tasks/{task['id']}/watchers", json={"name": " WangCheng "})
    assert saved.status_code == 200
    assert saved.json()["name"] == "WangCheng"
    listed = client.get(f"/api/tasks/{task['id']}/watchers")
    assert listed.status_code == 200
    assert [item["name"] for item in listed.json()] == ["WangCheng"]
    again = client.get(f"/api/projects/{created['id']}/tasks")
    assert again.json()[0]["status"] == "draft"
    rejected = client.post(f"/api/tasks/{task['id']}/watchers", json={"name": "  "})
    assert rejected.status_code == 400
    english = client.post(
        f"/api/tasks/{task['id']}/watchers",
        json={"name": "  "},
        headers={"Accept-Language": "en"},
    )
    assert english.json()["detail"] == "A watcher cannot be empty"
    duplicate = client.post(f"/api/tasks/{task['id']}/watchers", json={"name": "wangcheng"})
    assert duplicate.status_code == 400
    missing = client.get("/api/tasks/missing/watchers")
    assert missing.status_code == 400


def test_soft_delete_hides_task_without_changing_status():
    store = Store(":memory:")
    project = store.create_project("demo", "说明")
    task = store.create_task(project["id"], "待删", "还在草稿", priority="high")
    other = store.create_task(project["id"], "留下", "另一项")
    deleted = store.delete_task(task["id"])
    assert deleted["status"] == "draft"
    assert deleted["deleted_at"]
    assert store.get_task(task["id"])["status"] == "draft"
    assert [item["id"] for item in store.list_tasks(project["id"])] == [other["id"]]
    assert [item["id"] for item in store.list_tasks(project["id"], keyword="待删")] == []
    visible = store.list_tasks(project["id"], include_deleted=True)
    assert [item["id"] for item in visible] == [task["id"], other["id"]]
    board = store.dashboard()
    assert board["task_count"] == 1
    assert board["tasks_by_status"]["draft"] == 1
    with pytest.raises(DomainError):
        store.delete_task(task["id"])
    with pytest.raises(DomainError):
        store.transition(task["id"], "ready")
    assert store.get_task(task["id"])["status"] == "draft"
    with pytest.raises(DomainError):
        store.delete_task("missing")


def test_legacy_tasks_are_not_deleted(tmp_path: Path):
    legacy = tmp_path / "legacy-delete.sqlite3"
    conn = sqlite3.connect(legacy)
    conn.executescript(
        """
        CREATE TABLE projects (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL,
          repo_url TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE tasks (
          id TEXT PRIMARY KEY, project_id TEXT NOT NULL, parent_id TEXT,
          title TEXT NOT NULL, description TEXT NOT NULL, status TEXT NOT NULL,
          created_at TEXT NOT NULL, block_reason TEXT NOT NULL DEFAULT '',
          priority TEXT NOT NULL DEFAULT 'medium', due_date TEXT,
          tags_json TEXT NOT NULL DEFAULT '[]', assignee TEXT NOT NULL DEFAULT '',
          estimate_hours REAL
        );
        """
    )
    conn.execute(
        "INSERT INTO projects VALUES (?,?,?,?,?)",
        ("p1", "old", "说明", "", "2020-01-01T00:00:00+00:00"),
    )
    conn.execute(
        "INSERT INTO tasks (id,project_id,parent_id,title,description,status,created_at,priority) VALUES (?,?,?,?,?,?,?,?)",
        ("t1", "p1", None, "旧任务", "", "ready", "2020-01-01T00:00:00+00:00", "high"),
    )
    conn.commit()
    conn.close()
    upgraded = Store(str(legacy))
    assert upgraded.get_task("t1")["deleted_at"] is None
    assert [item["id"] for item in upgraded.list_tasks("p1")] == ["t1"]
    deleted = upgraded.delete_task("t1")
    assert deleted["status"] == "ready"
    assert deleted["deleted_at"]
    assert upgraded.list_tasks("p1") == []


def test_api_soft_delete_rejects_second_delete(tmp_path: Path):
    app = create_app(Store(":memory:"), tmp_path)
    client = TestClient(app)
    created = client.post("/api/projects", json={"name": "demo", "description": "说明"}).json()
    task = client.post(f"/api/projects/{created['id']}/tasks", json={"title": "待删", "priority": "low"}).json()
    saved = client.post(f"/api/tasks/{task['id']}/delete")
    assert saved.status_code == 200
    assert saved.json()["status"] == "draft"
    assert saved.json()["deleted_at"]
    listed = client.get(f"/api/projects/{created['id']}/tasks")
    assert listed.json() == []
    included = client.get(f"/api/projects/{created['id']}/tasks", params={"include_deleted": "true"})
    assert included.json()[0]["id"] == task["id"]
    again = client.post(f"/api/tasks/{task['id']}/delete")
    assert again.status_code == 400
    english = client.post(
        f"/api/tasks/{task['id']}/delete",
        headers={"Accept-Language": "en"},
    )
    assert english.json()["detail"] == "The task is already deleted"
    missing = client.post("/api/tasks/missing/delete")
    assert missing.status_code == 400


def test_unassigned_filter_keeps_priority_and_skips_deleted_tasks():
    store = Store(":memory:")
    project = store.create_project("demo", "说明")
    low = store.create_task(project["id"], "低且没人", "后做", priority="low")
    high = store.create_task(project["id"], "高且没人", "先做", priority="high", assignee="  ")
    owned = store.create_task(project["id"], "有人", "不匹配", assignee="WangCheng")
    gone = store.create_task(project["id"], "删掉的空位", "", priority="high")
    store.delete_task(gone["id"])
    assert [task["id"] for task in store.list_tasks(project["id"], unassigned=True)] == [high["id"], low["id"]]
    narrowed = store.list_tasks(project["id"], status="draft", keyword="先做", unassigned=True)
    assert [task["id"] for task in narrowed] == [high["id"]]
    assert [task["id"] for task in store.list_tasks(project["id"])] == [high["id"], owned["id"], low["id"]]
    with pytest.raises(DomainError):
        store.list_tasks(project["id"], assignee="WangCheng", unassigned=True)
    assert owned["assignee"] == "WangCheng"


def test_api_unassigned_filter_rejects_combined_assignee(tmp_path: Path):
    app = create_app(Store(":memory:"), tmp_path)
    client = TestClient(app)
    created = client.post("/api/projects", json={"name": "demo", "description": "说明"}).json()
    client.post(f"/api/projects/{created['id']}/tasks", json={"title": "没人", "priority": "low"})
    client.post(
        f"/api/projects/{created['id']}/tasks",
        json={"title": "有人", "priority": "high", "assignee": "wangcheng"},
    )
    listed = client.get(f"/api/projects/{created['id']}/tasks", params={"unassigned": "true"})
    assert listed.status_code == 200
    assert [item["title"] for item in listed.json()] == ["没人"]
    rejected = client.get(
        f"/api/projects/{created['id']}/tasks",
        params={"unassigned": "true", "assignee": "wangcheng"},
    )
    assert rejected.status_code == 400
    english = client.get(
        f"/api/projects/{created['id']}/tasks",
        params={"unassigned": "true", "assignee": "wangcheng"},
        headers={"Accept-Language": "en"},
    )
    assert english.json()["detail"] == "Cannot filter by assignee and unassigned at the same time"


def test_task_links_keep_metadata_and_do_not_change_status():
    store = Store(":memory:")
    project = store.create_project("demo", "说明")
    task = store.create_task(project["id"], "补文档", "附上说明", priority="high")
    first = store.add_link(task["id"], " HTTPS://example.com/spec ", " 设计 ")
    second = store.add_link(task["id"], "https://example.com/notes")
    assert first["url"] == "HTTPS://example.com/spec"
    assert first["title"] == "设计"
    assert second["title"] == ""
    assert store.get_task(task["id"])["status"] == "draft"
    assert [item["url"] for item in store.list_links(task["id"])] == [
        "HTTPS://example.com/spec",
        "https://example.com/notes",
    ]
    with pytest.raises(DomainError):
        store.add_link(task["id"], "https://example.com/SPEC")
    with pytest.raises(DomainError):
        store.add_link(task["id"], "  ")
    with pytest.raises(DomainError):
        store.add_link(task["id"], "javascript:alert(1)")
    with pytest.raises(DomainError):
        store.add_link(task["id"], "https://example.com/" + "a" * 500)
    with pytest.raises(DomainError):
        store.add_link(task["id"], "https://example.com/ok", "题" * 81)
    with pytest.raises(DomainError):
        store.add_link("missing", "https://example.com/missing")
    for index in range(6):
        store.add_link(task["id"], f"https://example.com/more-{index}")
    assert len(store.list_links(task["id"])) == 8
    with pytest.raises(DomainError):
        store.add_link(task["id"], "https://example.com/ninth")
    assert store.get_task(task["id"])["status"] == "draft"


def test_legacy_database_can_store_links(tmp_path: Path):
    legacy = tmp_path / "legacy-links.sqlite3"
    conn = sqlite3.connect(legacy)
    conn.executescript(
        """
        CREATE TABLE projects (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL,
          repo_url TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE tasks (
          id TEXT PRIMARY KEY, project_id TEXT NOT NULL, parent_id TEXT,
          title TEXT NOT NULL, description TEXT NOT NULL, status TEXT NOT NULL,
          created_at TEXT NOT NULL, block_reason TEXT NOT NULL DEFAULT '',
          priority TEXT NOT NULL DEFAULT 'medium', due_date TEXT,
          tags_json TEXT NOT NULL DEFAULT '[]', assignee TEXT NOT NULL DEFAULT '',
          estimate_hours REAL, deleted_at TEXT
        );
        """
    )
    conn.execute(
        "INSERT INTO projects VALUES (?,?,?,?,?)",
        ("p1", "old", "说明", "", "2020-01-01T00:00:00+00:00"),
    )
    conn.execute(
        "INSERT INTO tasks (id,project_id,parent_id,title,description,status,created_at,priority) VALUES (?,?,?,?,?,?,?,?)",
        ("t1", "p1", None, "旧任务", "", "ready", "2020-01-01T00:00:00+00:00", "low"),
    )
    conn.commit()
    conn.close()
    upgraded = Store(str(legacy))
    saved = upgraded.add_link("t1", "https://example.com/old", "旧链接")
    assert saved["title"] == "旧链接"
    assert upgraded.get_task("t1")["status"] == "ready"
    assert [item["url"] for item in upgraded.list_links("t1")] == ["https://example.com/old"]


def test_api_task_links_reject_empty_url(tmp_path: Path):
    app = create_app(Store(":memory:"), tmp_path)
    client = TestClient(app)
    created = client.post("/api/projects", json={"name": "demo", "description": "说明"}).json()
    task = client.post(f"/api/projects/{created['id']}/tasks", json={"title": "附链接"}).json()
    saved = client.post(
        f"/api/tasks/{task['id']}/links",
        json={"url": " https://example.com/a ", "title": " 说明 "},
    )
    assert saved.status_code == 200
    assert saved.json()["url"] == "https://example.com/a"
    assert saved.json()["title"] == "说明"
    listed = client.get(f"/api/tasks/{task['id']}/links")
    assert [item["title"] for item in listed.json()] == ["说明"]
    assert client.get(f"/api/projects/{created['id']}/tasks").json()[0]["status"] == "draft"
    rejected = client.post(f"/api/tasks/{task['id']}/links", json={"url": "  "})
    assert rejected.status_code == 400
    english = client.post(
        f"/api/tasks/{task['id']}/links",
        json={"url": "ftp://example.com/a"},
        headers={"Accept-Language": "en"},
    )
    assert english.json()["detail"] == "A link URL must be http or https and at most 500 characters"
    missing = client.get("/api/tasks/missing/links")
    assert missing.status_code == 400


def test_archive_project_hides_it_without_changing_tasks():
    store = Store(":memory:")
    project = store.create_project("demo", "说明")
    other = store.create_project("留下", "还在用")
    task = store.create_task(project["id"], "旧任务", "不要改状态", priority="high")
    kept = store.create_task(other["id"], "还在", "")
    archived = store.archive_project(project["id"])
    assert archived["archived_at"]
    assert store.get_task(task["id"])["status"] == "draft"
    assert [item["id"] for item in store.list_projects()] == [other["id"]]
    assert [item["id"] for item in store.list_projects(include_archived=True)] == [project["id"], other["id"]]
    assert [item["id"] for item in store.list_tasks(project["id"])] == [task["id"]]
    board = store.dashboard()
    assert board["project_count"] == 1
    assert board["task_count"] == 1
    assert board["tasks_by_status"]["draft"] == 1
    with pytest.raises(DomainError):
        store.archive_project(project["id"])
    with pytest.raises(DomainError):
        store.create_task(project["id"], "新的", "不行")
    assert [item["id"] for item in store.list_tasks(project["id"])] == [task["id"]]
    assert kept["status"] == "draft"
    with pytest.raises(DomainError):
        store.archive_project("missing")


def test_legacy_projects_are_not_archived(tmp_path: Path):
    legacy = tmp_path / "legacy-archive.sqlite3"
    conn = sqlite3.connect(legacy)
    conn.executescript(
        """
        CREATE TABLE projects (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL,
          repo_url TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE tasks (
          id TEXT PRIMARY KEY, project_id TEXT NOT NULL, parent_id TEXT,
          title TEXT NOT NULL, description TEXT NOT NULL, status TEXT NOT NULL,
          created_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        "INSERT INTO projects VALUES (?,?,?,?,?)",
        ("p1", "old", "说明", "", "2020-01-01T00:00:00+00:00"),
    )
    conn.execute(
        "INSERT INTO tasks (id,project_id,parent_id,title,description,status,created_at) VALUES (?,?,?,?,?,?,?)",
        ("t1", "p1", None, "旧任务", "", "ready", "2020-01-01T00:00:00+00:00"),
    )
    conn.commit()
    conn.close()
    upgraded = Store(str(legacy))
    assert upgraded.get_project("p1")["archived_at"] is None
    assert [item["id"] for item in upgraded.list_projects()] == ["p1"]
    archived = upgraded.archive_project("p1")
    assert archived["archived_at"]
    assert upgraded.get_task("t1")["status"] == "ready"
    assert upgraded.list_projects() == []


def test_api_archive_project_rejects_second_archive(tmp_path: Path):
    app = create_app(Store(":memory:"), tmp_path)
    client = TestClient(app)
    created = client.post("/api/projects", json={"name": "demo", "description": "说明"}).json()
    client.post(f"/api/projects/{created['id']}/tasks", json={"title": "留下"})
    saved = client.post(f"/api/projects/{created['id']}/archive")
    assert saved.status_code == 200
    assert saved.json()["archived_at"]
    listed = client.get("/api/projects")
    assert listed.json() == []
    included = client.get("/api/projects", params={"include_archived": "true"})
    assert included.json()[0]["id"] == created["id"]
    again = client.post(f"/api/projects/{created['id']}/archive")
    assert again.status_code == 400
    english = client.post(
        f"/api/projects/{created['id']}/archive",
        headers={"Accept-Language": "en"},
    )
    assert english.json()["detail"] == "The project is already archived"
    rejected = client.post(f"/api/projects/{created['id']}/tasks", json={"title": "新的"})
    assert rejected.status_code == 400
    assert client.get(f"/api/projects/{created['id']}/tasks").json()[0]["status"] == "draft"


def test_bulk_transition_rolls_back_when_any_task_cannot_move():
    store = Store(":memory:")
    project = store.create_project("demo", "说明")
    first = store.create_task(project["id"], "甲", "")
    second = store.create_task(project["id"], "乙", "", priority="high")
    moved = store.transition_many([f" {first['id']} ", second["id"]], "ready")
    assert [item["status"] for item in moved] == ["ready", "ready"]
    store.transition(first["id"], "blocked", "等资料")
    with pytest.raises(DomainError):
        store.transition_many([first["id"], second["id"]], "ready")
    assert store.get_task(first["id"])["status"] == "blocked"
    assert store.get_task(second["id"])["status"] == "ready"
    gone = store.create_task(project["id"], "删", "")
    store.delete_task(gone["id"])
    with pytest.raises(DomainError):
        store.transition_many([first["id"], gone["id"]], "ready")
    assert store.get_task(first["id"])["status"] == "blocked"
    with pytest.raises(DomainError):
        store.transition_many([], "ready")
    with pytest.raises(DomainError):
        store.transition_many([first["id"], first["id"]], "ready")
    with pytest.raises(DomainError):
        store.transition_many([f"t{index}" for index in range(21)], "ready")
    with pytest.raises(DomainError):
        store.transition_many("ready", "ready")
    with pytest.raises(DomainError):
        store.transition_many([second["id"], "missing"], "blocked", "原因")
    assert store.get_task(second["id"])["status"] == "ready"
    blocked = store.transition_many([second["id"]], "blocked", " 等接口 ")
    assert blocked[0]["status"] == "blocked"
    assert blocked[0]["block_reason"] == "等接口"
    fresh = store.create_task(project["id"], "丙", "")
    with pytest.raises(DomainError):
        store.transition_many([fresh["id"]], "blocked", "  ")
    assert store.get_task(fresh["id"])["status"] == "draft"


def test_api_bulk_transition_rejects_empty_list(tmp_path: Path):
    app = create_app(Store(":memory:"), tmp_path)
    client = TestClient(app)
    created = client.post("/api/projects", json={"name": "demo", "description": "说明"}).json()
    first = client.post(f"/api/projects/{created['id']}/tasks", json={"title": "甲"}).json()
    second = client.post(f"/api/projects/{created['id']}/tasks", json={"title": "乙", "priority": "high"}).json()
    saved = client.post(
        "/api/tasks/bulk-transition",
        json={"task_ids": [first["id"], second["id"]], "status": "ready"},
    )
    assert saved.status_code == 200
    assert [item["status"] for item in saved.json()] == ["ready", "ready"]
    rejected = client.post("/api/tasks/bulk-transition", json={"task_ids": [], "status": "ready"})
    assert rejected.status_code == 400
    english = client.post(
        "/api/tasks/bulk-transition",
        json={"task_ids": [], "status": "ready"},
        headers={"Accept-Language": "en"},
    )
    assert english.json()["detail"] == "At least one task is required"
    partial = client.post(
        "/api/tasks/bulk-transition",
        json={"task_ids": [first["id"], "missing"], "status": "running"},
    )
    assert partial.status_code == 400
    listed = client.get(f"/api/projects/{created['id']}/tasks")
    assert [item["status"] for item in listed.json()] == ["ready", "ready"]


def test_restore_task_clears_deleted_at_without_changing_status():
    store = Store(":memory:")
    project = store.create_project("demo", "说明")
    task = store.create_task(project["id"], "待恢复", "还在草稿", priority="high")
    other = store.create_task(project["id"], "留下", "另一项")
    store.delete_task(task["id"])
    assert [item["id"] for item in store.list_tasks(project["id"])] == [other["id"]]
    restored = store.restore_task(task["id"])
    assert restored["status"] == "draft"
    assert restored["deleted_at"] is None
    assert restored["priority"] == "high"
    assert [item["id"] for item in store.list_tasks(project["id"])] == [task["id"], other["id"]]
    board = store.dashboard()
    assert board["task_count"] == 2
    assert board["tasks_by_status"]["draft"] == 2
    with pytest.raises(DomainError):
        store.restore_task(task["id"])
    assert store.get_task(task["id"])["status"] == "draft"
    with pytest.raises(DomainError):
        store.restore_task("missing")
    store.archive_project(project["id"])
    store.delete_task(task["id"])
    brought_back = store.restore_task(task["id"])
    assert brought_back["status"] == "draft"
    assert brought_back["deleted_at"] is None


def test_api_restore_rejects_task_that_is_not_deleted(tmp_path: Path):
    app = create_app(Store(":memory:"), tmp_path)
    client = TestClient(app)
    created = client.post("/api/projects", json={"name": "demo", "description": "说明"}).json()
    task = client.post(f"/api/projects/{created['id']}/tasks", json={"title": "待恢复", "priority": "low"}).json()
    early = client.post(f"/api/tasks/{task['id']}/restore")
    assert early.status_code == 400
    english = client.post(
        f"/api/tasks/{task['id']}/restore",
        headers={"Accept-Language": "en"},
    )
    assert english.json()["detail"] == "The task is not deleted"
    client.post(f"/api/tasks/{task['id']}/delete")
    saved = client.post(f"/api/tasks/{task['id']}/restore")
    assert saved.status_code == 200
    assert saved.json()["status"] == "draft"
    assert saved.json()["deleted_at"] is None
    listed = client.get(f"/api/projects/{created['id']}/tasks")
    assert [item["id"] for item in listed.json()] == [task["id"]]
    missing = client.post("/api/tasks/missing/restore")
    assert missing.status_code == 400


def test_task_dependencies_reject_cycles_and_keep_status():
    store = Store(":memory:")
    project = store.create_project("demo", "说明")
    other = store.create_project("别的", "另一个项目")
    first = store.create_task(project["id"], "甲", "", priority="high")
    second = store.create_task(project["id"], "乙", "")
    third = store.create_task(project["id"], "丙", "")
    foreign = store.create_task(other["id"], "外", "")
    saved = store.add_dependency(first["id"], f" {second['id']} ")
    assert saved["depends_on"] == second["id"]
    assert store.get_task(first["id"])["status"] == "draft"
    store.add_dependency(second["id"], third["id"])
    assert [item["depends_on"] for item in store.list_dependencies(first["id"])] == [second["id"]]
    with pytest.raises(DomainError):
        store.add_dependency(third["id"], first["id"])
    with pytest.raises(DomainError):
        store.add_dependency(first["id"], second["id"])
    with pytest.raises(DomainError):
        store.add_dependency(first["id"], first["id"])
    with pytest.raises(DomainError):
        store.add_dependency(first["id"], "  ")
    with pytest.raises(DomainError):
        store.add_dependency(first["id"], foreign["id"])
    with pytest.raises(DomainError):
        store.add_dependency(first["id"], "missing")
    gone = store.create_task(project["id"], "删", "")
    store.delete_task(gone["id"])
    with pytest.raises(DomainError):
        store.add_dependency(first["id"], gone["id"])
    with pytest.raises(DomainError):
        store.add_dependency(gone["id"], first["id"])
    assert store.get_task(first["id"])["status"] == "draft"
    assert [item["depends_on"] for item in store.list_dependencies(second["id"])] == [third["id"]]
    for index in range(7):
        extra = store.create_task(project["id"], f"补{index}", "")
        store.add_dependency(first["id"], extra["id"])
    assert len(store.list_dependencies(first["id"])) == 8
    overflow = store.create_task(project["id"], "第九", "")
    with pytest.raises(DomainError):
        store.add_dependency(first["id"], overflow["id"])
    assert store.get_task(first["id"])["status"] == "draft"


def test_legacy_database_can_store_dependencies(tmp_path: Path):
    legacy = tmp_path / "legacy-deps.sqlite3"
    conn = sqlite3.connect(legacy)
    conn.executescript(
        """
        CREATE TABLE projects (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL,
          repo_url TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE tasks (
          id TEXT PRIMARY KEY, project_id TEXT NOT NULL, parent_id TEXT,
          title TEXT NOT NULL, description TEXT NOT NULL, status TEXT NOT NULL,
          created_at TEXT NOT NULL, block_reason TEXT NOT NULL DEFAULT '',
          priority TEXT NOT NULL DEFAULT 'medium', due_date TEXT,
          tags_json TEXT NOT NULL DEFAULT '[]', assignee TEXT NOT NULL DEFAULT '',
          estimate_hours REAL, deleted_at TEXT
        );
        """
    )
    conn.execute(
        "INSERT INTO projects VALUES (?,?,?,?,?)",
        ("p1", "old", "说明", "", "2020-01-01T00:00:00+00:00"),
    )
    conn.execute(
        "INSERT INTO tasks (id,project_id,parent_id,title,description,status,created_at,priority) VALUES (?,?,?,?,?,?,?,?)",
        ("t1", "p1", None, "旧任务", "", "ready", "2020-01-01T00:00:00+00:00", "low"),
    )
    conn.execute(
        "INSERT INTO tasks (id,project_id,parent_id,title,description,status,created_at,priority) VALUES (?,?,?,?,?,?,?,?)",
        ("t2", "p1", None, "前置", "", "draft", "2020-01-02T00:00:00+00:00", "high"),
    )
    conn.commit()
    conn.close()
    upgraded = Store(str(legacy))
    saved = upgraded.add_dependency("t1", "t2")
    assert saved["depends_on"] == "t2"
    assert upgraded.get_task("t1")["status"] == "ready"
    assert [item["depends_on"] for item in upgraded.list_dependencies("t1")] == ["t2"]


def test_api_task_dependencies_reject_cycle(tmp_path: Path):
    app = create_app(Store(":memory:"), tmp_path)
    client = TestClient(app)
    created = client.post("/api/projects", json={"name": "demo", "description": "说明"}).json()
    first = client.post(f"/api/projects/{created['id']}/tasks", json={"title": "甲"}).json()
    second = client.post(f"/api/projects/{created['id']}/tasks", json={"title": "乙"}).json()
    saved = client.post(f"/api/tasks/{first['id']}/dependencies", json={"depends_on": second["id"]})
    assert saved.status_code == 200
    assert saved.json()["depends_on"] == second["id"]
    listed = client.get(f"/api/tasks/{first['id']}/dependencies")
    assert [item["depends_on"] for item in listed.json()] == [second["id"]]
    assert client.get(f"/api/projects/{created['id']}/tasks").json()[0]["status"] == "draft"
    rejected = client.post(f"/api/tasks/{second['id']}/dependencies", json={"depends_on": first["id"]})
    assert rejected.status_code == 400
    english = client.post(
        f"/api/tasks/{second['id']}/dependencies",
        json={"depends_on": first["id"]},
        headers={"Accept-Language": "en"},
    )
    assert english.json()["detail"] == "Dependencies cannot form a cycle"
    missing = client.get("/api/tasks/missing/dependencies")
    assert missing.status_code == 400


def test_due_soon_filter_skips_overdue_accepted_and_deleted_tasks():
    store = Store(":memory:")
    project = store.create_project("demo", "说明")
    today = datetime.now(timezone.utc).date()
    past = (today - timedelta(days=1)).isoformat()
    soon_low = store.create_task(project["id"], "低且将到", "补文档", priority="low", due_date=(today + timedelta(days=2)).isoformat())
    soon_high = store.create_task(project["id"], "高且今天", "先处理", priority="high", due_date=today.isoformat())
    store.create_task(project["id"], "太远", "以后做", due_date=(today + timedelta(days=3)).isoformat())
    store.create_task(project["id"], "已经过期", "不算即将到期", due_date=past)
    store.create_task(project["id"], "没有日期", "不参与")
    done = store.create_task(project["id"], "已经验收", "今天但已完成", priority="high", due_date=today.isoformat())
    store.transition(done["id"], "ready")
    store.transition(done["id"], "running")
    store.transition(done["id"], "review")
    store.add_review(done["id"], "完成", "low", True)
    gone = store.create_task(project["id"], "删掉的今天", "", priority="high", due_date=today.isoformat())
    store.delete_task(gone["id"])
    soon = store.list_tasks(project["id"], due_within=2)
    assert [task["id"] for task in soon] == [soon_high["id"], soon_low["id"]]
    today_only = store.list_tasks(project["id"], due_within=0)
    assert [task["id"] for task in today_only] == [soon_high["id"]]
    narrowed = store.list_tasks(project["id"], status="draft", keyword="补文档", due_within=2)
    assert [task["id"] for task in narrowed] == [soon_low["id"]]
    overdue = store.list_tasks(project["id"], overdue=True)
    assert [task["title"] for task in overdue] == ["已经过期"]
    with pytest.raises(DomainError):
        store.list_tasks(project["id"], overdue=True, due_within=1)
    with pytest.raises(DomainError):
        store.list_tasks(project["id"], due_within=-1)
    with pytest.raises(DomainError):
        store.list_tasks(project["id"], due_within=31)
    with pytest.raises(DomainError):
        store.list_tasks(project["id"], due_within=True)
    assert store.get_task(soon_high["id"])["status"] == "draft"


def test_api_due_soon_filter_rejects_combined_overdue(tmp_path: Path):
    app = create_app(Store(":memory:"), tmp_path)
    client = TestClient(app)
    created = client.post("/api/projects", json={"name": "demo", "description": "说明"}).json()
    today = datetime.now(timezone.utc).date().isoformat()
    client.post(
        f"/api/projects/{created['id']}/tasks",
        json={"title": "今天", "priority": "low", "due_date": today},
    )
    listed = client.get(f"/api/projects/{created['id']}/tasks", params={"due_within": 0})
    assert listed.status_code == 200
    assert [item["title"] for item in listed.json()] == ["今天"]
    assert listed.json()[0]["status"] == "draft"
    rejected = client.get(
        f"/api/projects/{created['id']}/tasks",
        params={"due_within": 1, "overdue": "true"},
    )
    assert rejected.status_code == 400
    english = client.get(
        f"/api/projects/{created['id']}/tasks",
        params={"due_within": 1, "overdue": "true"},
        headers={"Accept-Language": "en"},
    )
    assert english.json()["detail"] == "Cannot filter by overdue and due soon at the same time"


def test_export_activity_skips_deleted_tasks_and_keeps_status(tmp_path: Path):
    app = create_app(Store(":memory:"), tmp_path)
    client = TestClient(app)
    created = client.post("/api/projects", json={"name": "demo", "description": "说明"}).json()
    kept = client.post(f"/api/projects/{created['id']}/tasks", json={"title": "留下", "priority": "high"}).json()
    dropped = client.post(f"/api/projects/{created['id']}/tasks", json={"title": "删掉"}).json()
    first = client.post(f"/api/tasks/{dropped['id']}/notes", json={"body": "先写的", "author": "ada"}).json()
    second = client.post(f"/api/tasks/{kept['id']}/notes", json={"body": "后写的", "author": "ada"}).json()
    client.post(f"/api/tasks/{dropped['id']}/delete")
    exported = client.get(f"/api/projects/{created['id']}/activity/export")
    assert exported.status_code == 200
    body = exported.json()
    assert body["version"] == 1
    assert body["project_id"] == created["id"]
    assert [item["id"] for item in body["notes"]] == [second["id"]]
    assert body["notes"][0]["body"] == "后写的"
    assert body["notes"][0]["task_title"] == "留下"
    assert body["notes"][0]["author"] == "ada"
    assert "deleted_at" not in body["notes"][0]
    again = client.get(f"/api/projects/{created['id']}/activity/export", params={"include_deleted": "true"})
    included = {item["id"]: item for item in again.json()["notes"]}
    assert [item["id"] for item in again.json()["notes"]] == [first["id"], second["id"]]
    assert included[first["id"]]["deleted_at"]
    assert included[second["id"]]["deleted_at"] is None
    listed = client.get(f"/api/projects/{created['id']}/tasks")
    assert listed.json()[0]["id"] == kept["id"]
    assert listed.json()[0]["status"] == "draft"
    client.post(f"/api/projects/{created['id']}/archive")
    archived = client.get(f"/api/projects/{created['id']}/activity/export")
    assert archived.status_code == 200
    assert [item["id"] for item in archived.json()["notes"]] == [second["id"]]
    missing = client.get("/api/projects/missing/activity/export")
    assert missing.status_code == 400


def test_unarchive_project_shows_it_again_without_changing_tasks():
    store = Store(":memory:")
    project = store.create_project("demo", "说明")
    other = store.create_project("留下", "还在用")
    task = store.create_task(project["id"], "旧任务", "不要改状态", priority="high")
    with pytest.raises(DomainError):
        store.unarchive_project(project["id"])
    store.archive_project(project["id"])
    assert [item["id"] for item in store.list_projects()] == [other["id"]]
    restored = store.unarchive_project(project["id"])
    assert restored["archived_at"] is None
    assert store.get_task(task["id"])["status"] == "draft"
    assert [item["id"] for item in store.list_projects()] == [project["id"], other["id"]]
    board = store.dashboard()
    assert board["project_count"] == 2
    assert board["task_count"] == 1
    created = store.create_task(project["id"], "新的", "可以再建")
    assert created["status"] == "draft"
    with pytest.raises(DomainError):
        store.unarchive_project(project["id"])
    with pytest.raises(DomainError):
        store.unarchive_project("missing")
    assert store.get_task(task["id"])["status"] == "draft"


def test_api_unarchive_rejects_project_that_is_not_archived(tmp_path: Path):
    app = create_app(Store(":memory:"), tmp_path)
    client = TestClient(app)
    created = client.post("/api/projects", json={"name": "demo", "description": "说明"}).json()
    client.post(f"/api/projects/{created['id']}/tasks", json={"title": "留下"})
    early = client.post(f"/api/projects/{created['id']}/unarchive")
    assert early.status_code == 400
    english = client.post(
        f"/api/projects/{created['id']}/unarchive",
        headers={"Accept-Language": "en"},
    )
    assert english.json()["detail"] == "The project is not archived"
    client.post(f"/api/projects/{created['id']}/archive")
    saved = client.post(f"/api/projects/{created['id']}/unarchive")
    assert saved.status_code == 200
    assert saved.json()["archived_at"] is None
    listed = client.get("/api/projects")
    assert listed.json()[0]["id"] == created["id"]
    assert client.get(f"/api/projects/{created['id']}/tasks").json()[0]["status"] == "draft"
    again = client.post(f"/api/projects/{created['id']}/tasks", json={"title": "新的"})
    assert again.status_code == 200
    missing = client.post("/api/projects/missing/unarchive")
    assert missing.status_code == 400


def test_export_tasks_json_skips_deleted_and_keeps_status(tmp_path: Path):
    app = create_app(Store(":memory:"), tmp_path)
    client = TestClient(app)
    created = client.post("/api/projects", json={"name": "demo", "description": "说明"}).json()
    kept = client.post(
        f"/api/projects/{created['id']}/tasks",
        json={"title": "留下", "priority": "high", "tags": ["api"]},
    ).json()
    dropped = client.post(f"/api/projects/{created['id']}/tasks", json={"title": "删掉"}).json()
    client.post(f"/api/tasks/{dropped['id']}/delete")
    exported = client.get(f"/api/projects/{created['id']}/tasks/export")
    assert exported.status_code == 200
    body = exported.json()
    assert body["version"] == 1
    assert body["project_id"] == created["id"]
    assert [item["id"] for item in body["tasks"]] == [kept["id"]]
    assert body["tasks"][0]["title"] == "留下"
    assert body["tasks"][0]["status"] == "draft"
    assert body["tasks"][0]["priority"] == "high"
    assert body["tasks"][0]["tags"] == ["api"]
    assert "deleted_at" not in body["tasks"][0]
    again = client.get(f"/api/projects/{created['id']}/tasks/export", params={"include_deleted": "true"})
    included = {item["id"]: item for item in again.json()["tasks"]}
    assert included[dropped["id"]]["deleted_at"]
    assert included[kept["id"]]["deleted_at"] is None
    listed = client.get(f"/api/projects/{created['id']}/tasks")
    assert listed.json()[0]["id"] == kept["id"]
    assert listed.json()[0]["status"] == "draft"
    client.post(f"/api/projects/{created['id']}/archive")
    archived = client.get(f"/api/projects/{created['id']}/tasks/export")
    assert archived.status_code == 200
    assert [item["id"] for item in archived.json()["tasks"]] == [kept["id"]]
    missing = client.get("/api/projects/missing/tasks/export")
    assert missing.status_code == 400


@pytest.mark.parametrize("estimate", ["NaN", 1e-12])
def test_invalid_estimates_fail_cleanly_without_creating_a_task(tmp_path, estimate):
    client = TestClient(create_app(Store(":memory:"), tmp_path))
    project = client.post("/api/projects", json={"name": "demo", "description": "estimate test"}).json()
    path = f"/api/projects/{project['id']}/tasks"
    assert client.post(path, json={"title": "invalid", "estimate_hours": estimate}).status_code == 400
    assert client.get(path).json() == []


def test_oversize_integer_estimate_is_a_domain_error():
    store = Store(":memory:")
    project = store.create_project("demo", "estimate test")
    with pytest.raises(DomainError):
        store.create_task(project["id"], "invalid", "", estimate_hours=10 ** 400)
