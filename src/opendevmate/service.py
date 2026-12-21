"""项目、任务状态、扫描、执行记录和仪表盘。不调用外部 Agent。"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "dist", "build", "target"}
LANGS = {
    ".java": "Java",
    ".py": "Python",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".js": "JavaScript",
    ".go": "Go",
    ".sql": "SQL",
    ".yml": "YAML",
    ".yaml": "YAML",
}
TRANSITIONS = {
    "draft": {"ready", "blocked"},
    "ready": {"running", "blocked"},
    "running": {"review", "blocked"},
    "review": {"accepted", "running", "blocked"},
    "blocked": {"ready"},
    "accepted": set(),
}
KNOWLEDGE_KINDS = {"spec", "decision", "constraint", "note"}
RISKS = {"info", "low", "medium", "high"}
PRIORITIES = {"low", "medium", "high"}
PRIORITY_RANK = {"high": 0, "medium": 1, "low": 2}
MAX_TAGS = 8
MAX_NOTE = 500
MAX_WATCHERS = 8
MAX_LINKS = 8
MAX_LINK_TITLE = 80
MAX_BULK = 20
MAX_DEPENDENCIES = 8
TAG_RE = re.compile(r"^[\w-]{1,32}$")
ASSIGNEE_RE = re.compile(r"^[\w.-]{1,64}$")


class DomainError(ValueError):
    """调用方可以修正的业务错误。"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _id() -> str:
    return uuid.uuid4().hex


class Store:
    def __init__(self, path: str = ":memory:"):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS projects (
              id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL,
              repo_url TEXT NOT NULL, created_at TEXT NOT NULL, archived_at TEXT
            );
            CREATE TABLE IF NOT EXISTS tasks (
              id TEXT PRIMARY KEY, project_id TEXT NOT NULL, parent_id TEXT,
              title TEXT NOT NULL, description TEXT NOT NULL, status TEXT NOT NULL,
              created_at TEXT NOT NULL, block_reason TEXT NOT NULL DEFAULT '',
              priority TEXT NOT NULL DEFAULT 'medium', due_date TEXT,
              tags_json TEXT NOT NULL DEFAULT '[]', assignee TEXT NOT NULL DEFAULT '',
              estimate_hours REAL, deleted_at TEXT
            );
            CREATE TABLE IF NOT EXISTS executions (
              id TEXT PRIMARY KEY, task_id TEXT NOT NULL, instruction TEXT NOT NULL,
              status TEXT NOT NULL, log TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS diffs (
              id TEXT PRIMARY KEY, task_id TEXT NOT NULL, summary TEXT NOT NULL,
              files_json TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS test_runs (
              id TEXT PRIMARY KEY, task_id TEXT NOT NULL, passed INTEGER NOT NULL,
              failed INTEGER NOT NULL, summary TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS reviews (
              id TEXT PRIMARY KEY, task_id TEXT NOT NULL, findings TEXT NOT NULL,
              risk TEXT NOT NULL, accepted INTEGER NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS knowledge (
              id TEXT PRIMARY KEY, project_id TEXT NOT NULL, kind TEXT NOT NULL,
              title TEXT NOT NULL, body TEXT NOT NULL, source TEXT NOT NULL,
              created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scans (
              id TEXT PRIMARY KEY, project_id TEXT NOT NULL, payload_json TEXT NOT NULL,
              created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_scans_project_time ON scans(project_id, created_at);
            CREATE TABLE IF NOT EXISTS contracts (
              task_id TEXT PRIMARY KEY, acceptance_json TEXT NOT NULL, touches_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS task_notes (
              id TEXT PRIMARY KEY, task_id TEXT NOT NULL, author TEXT NOT NULL DEFAULT '',
              body TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS task_watchers (
              id TEXT PRIMARY KEY, task_id TEXT NOT NULL, name TEXT NOT NULL,
              created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS task_links (
              id TEXT PRIMARY KEY, task_id TEXT NOT NULL, title TEXT NOT NULL DEFAULT '',
              url TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS task_dependencies (
              id TEXT PRIMARY KEY, task_id TEXT NOT NULL, depends_on TEXT NOT NULL,
              created_at TEXT NOT NULL
            );
            """
        )
        project_columns = {row[1] for row in self.conn.execute("PRAGMA table_info(projects)")}
        if "archived_at" not in project_columns:
            self.conn.execute("ALTER TABLE projects ADD COLUMN archived_at TEXT")
            self.conn.commit()
        columns = {row[1] for row in self.conn.execute("PRAGMA table_info(tasks)")}
        if "block_reason" not in columns:
            self.conn.execute("ALTER TABLE tasks ADD COLUMN block_reason TEXT NOT NULL DEFAULT ''")
            self.conn.commit()
        if "priority" not in columns:
            self.conn.execute("ALTER TABLE tasks ADD COLUMN priority TEXT NOT NULL DEFAULT 'medium'")
            self.conn.commit()
        if "due_date" not in columns:
            self.conn.execute("ALTER TABLE tasks ADD COLUMN due_date TEXT")
            self.conn.commit()
        if "tags_json" not in columns:
            self.conn.execute("ALTER TABLE tasks ADD COLUMN tags_json TEXT NOT NULL DEFAULT '[]'")
            self.conn.commit()
        if "assignee" not in columns:
            self.conn.execute("ALTER TABLE tasks ADD COLUMN assignee TEXT NOT NULL DEFAULT ''")
            self.conn.commit()
        if "estimate_hours" not in columns:
            self.conn.execute("ALTER TABLE tasks ADD COLUMN estimate_hours REAL")
            self.conn.commit()
        if "deleted_at" not in columns:
            self.conn.execute("ALTER TABLE tasks ADD COLUMN deleted_at TEXT")
            self.conn.commit()

    def create_project(self, name: str, description: str, repo_url: str = "") -> dict:
        name = name.strip()
        description = description.strip()
        if not name or not description:
            raise DomainError("项目名称和说明都不能为空")
        row = {"id": _id(), "name": name, "description": description, "repo_url": repo_url.strip(), "created_at": _now()}
        self.conn.execute(
            "INSERT INTO projects (id,name,description,repo_url,created_at) VALUES (:id,:name,:description,:repo_url,:created_at)",
            row,
        )
        self.conn.commit()
        return row

    def list_projects(self, include_archived: bool = False) -> list[dict]:
        rows = [dict(r) for r in self.conn.execute("SELECT * FROM projects ORDER BY created_at")]
        if include_archived:
            return rows
        return [row for row in rows if not row.get("archived_at")]

    def archive_project(self, project_id: str) -> dict:
        """归档项目。不删除任务，也不改变任务状态。"""
        project = self.get_project(project_id)
        if project.get("archived_at"):
            raise DomainError("项目已经归档")
        self.conn.execute("UPDATE projects SET archived_at=? WHERE id=?", (_now(), project_id))
        self.conn.commit()
        return self.get_project(project_id)

    def unarchive_project(self, project_id: str) -> dict:
        """取消归档。不删除任务，也不改变任务状态。"""
        project = self.get_project(project_id)
        if not project.get("archived_at"):
            raise DomainError("项目还没有归档")
        self.conn.execute("UPDATE projects SET archived_at=NULL WHERE id=?", (project_id,))
        self.conn.commit()
        return self.get_project(project_id)

    def get_project(self, project_id: str) -> dict:
        row = self.conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        if row is None:
            raise DomainError("项目不存在")
        return dict(row)

    def create_task(
        self,
        project_id: str,
        title: str,
        description: str,
        parent_id: str | None = None,
        priority: str = "medium",
        due_date: str | None = None,
        tags: list[str] | None = None,
        assignee: str | None = None,
        estimate_hours: float | int | str | None = None,
    ) -> dict:
        project = self.get_project(project_id)
        if project.get("archived_at"):
            raise DomainError("已归档的项目不能新建任务")
        title = title.strip()
        if not title:
            raise DomainError("任务标题不能为空")
        priority_name = str(priority or "").strip().lower()
        if priority_name not in PRIORITIES:
            raise DomainError("优先级必须是 low、medium 或 high")
        due = _normalize_due_date(due_date)
        cleaned_tags = _normalize_tags(tags)
        assignee_name = _normalize_assignee(assignee)
        hours = _normalize_estimate(estimate_hours)
        if parent_id:
            parent = self.get_task(parent_id)
            if parent["project_id"] != project_id:
                raise DomainError("子任务必须属于同一个项目")
        row = {
            "id": _id(),
            "project_id": project_id,
            "parent_id": parent_id,
            "title": title,
            "description": description.strip(),
            "status": "draft",
            "created_at": _now(),
            "priority": priority_name,
            "due_date": due,
            "tags_json": json.dumps(cleaned_tags, ensure_ascii=False),
            "assignee": assignee_name,
            "estimate_hours": hours,
        }
        self.conn.execute(
            "INSERT INTO tasks (id,project_id,parent_id,title,description,status,created_at,priority,due_date,tags_json,assignee,estimate_hours) VALUES (:id,:project_id,:parent_id,:title,:description,:status,:created_at,:priority,:due_date,:tags_json,:assignee,:estimate_hours)",
            row,
        )
        self.conn.commit()
        return self.get_task(row["id"])

    def list_tasks(
        self,
        project_id: str | None = None,
        status: str | None = None,
        keyword: str | None = None,
        overdue: bool = False,
        tag: str | None = None,
        assignee: str | None = None,
        include_deleted: bool = False,
        unassigned: bool = False,
        due_within: int | None = None,
    ) -> list[dict]:
        """按状态、关键字、是否过期、标签和负责人筛选，再按优先级从高到低排列。同一优先级按创建时间。默认不列出已软删除的任务。"""
        status_name = (status or "").strip()
        if status_name and status_name not in TRANSITIONS:
            raise DomainError("状态必须是 draft、ready、running、review、blocked 或 accepted")
        needle = (keyword or "").strip().casefold()
        wanted_tag = _normalize_tag_filter(tag)
        wanted_assignee = _normalize_assignee_filter(assignee)
        soon_days = _normalize_due_within(due_within)
        if unassigned and wanted_assignee:
            raise DomainError("不能同时按负责人和未分配筛选")
        if overdue and soon_days is not None:
            raise DomainError("不能同时按已过期和即将到期筛选")
        conditions = []
        params = []
        if project_id:
            conditions.append("project_id = ?")
            params.append(project_id)
        if soon_days is not None:
            # due_date is stored in normalized ISO date order. Compute the UTC
            # window once and avoid decoding tags on rows outside the window.
            today = datetime.now(timezone.utc).date()
            conditions.append("status != 'accepted' AND due_date BETWEEN ? AND ?")
            params.extend([today.isoformat(), (today + timedelta(days=soon_days)).isoformat()])
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        rows = self.conn.execute("SELECT * FROM tasks" + where + " ORDER BY created_at", params)
        tasks = [_present_task(row) for row in rows]
        if not include_deleted:
            tasks = [task for task in tasks if not task.get("deleted_at")]
        if status_name:
            tasks = [task for task in tasks if task["status"] == status_name]
        if needle:
            tasks = [task for task in tasks if _task_matches(task, needle)]
        if wanted_tag:
            tasks = [task for task in tasks if wanted_tag in task["tags"]]
        if wanted_assignee:
            tasks = [task for task in tasks if (task.get("assignee") or "").casefold() == wanted_assignee]
        if unassigned:
            tasks = [task for task in tasks if not (task.get("assignee") or "")]
        if overdue:
            today = datetime.now(timezone.utc).date().isoformat()
            tasks = [task for task in tasks if _is_overdue(task, today)]
        tasks.sort(key=_priority_key)
        return tasks

    def export_tasks(self, project_id: str, include_deleted: bool = False) -> dict:
        """导出任务 JSON。默认不含已软删除的任务，也不改任务状态。"""
        self.get_project(project_id)
        tasks = self.list_tasks(project_id, include_deleted=include_deleted)
        rows = []
        for task in tasks:
            row = {
                "id": task["id"],
                "parent_id": task.get("parent_id"),
                "title": task.get("title") or "",
                "description": task.get("description") or "",
                "status": task.get("status"),
                "priority": task.get("priority"),
                "assignee": task.get("assignee") or "",
                "due_date": task.get("due_date"),
                "tags": list(task.get("tags") or []),
                "estimate_hours": task.get("estimate_hours"),
                "block_reason": task.get("block_reason") or "",
                "created_at": task.get("created_at"),
            }
            if include_deleted:
                row["deleted_at"] = task.get("deleted_at")
            rows.append(row)
        return {"version": 1, "project_id": project_id, "tasks": rows}

    def export_activity(self, project_id: str, include_deleted: bool = False) -> dict:
        """导出活动备注 JSON。默认不含已软删除任务上的备注，也不改任务状态。"""
        self.get_project(project_id)
        # Read the export in a single snapshot, without loading tasks without notes.
        query = """
            SELECT n.id, n.task_id, t.title AS task_title, n.author, n.body, n.created_at
        """
        if include_deleted:
            query += ", t.deleted_at"
        query += """
            FROM task_notes AS n
            JOIN tasks AS t ON t.id = n.task_id
            WHERE t.project_id = ?
        """
        if not include_deleted:
            query += " AND COALESCE(t.deleted_at, '') = ''"
        query += " ORDER BY n.created_at, n.id"
        notes = [dict(row) for row in self.conn.execute(query, (project_id,))]
        return {"version": 1, "project_id": project_id, "notes": notes}

    def add_note(self, task_id: str, body: str, author: str = "") -> dict:
        """给任务记一条活动备注。任何状态都可以记，不改变任务状态。"""
        self.get_task(task_id)
        text = str(body or "").strip()
        if not text:
            raise DomainError("备注不能为空")
        if len(text) > MAX_NOTE:
            raise DomainError("备注最多 500 个字符")
        author_name = _normalize_assignee(author)
        row = {
            "id": _id(),
            "task_id": task_id,
            "author": author_name,
            "body": text,
            "created_at": _now(),
        }
        self.conn.execute(
            "INSERT INTO task_notes (id,task_id,author,body,created_at) VALUES (:id,:task_id,:author,:body,:created_at)",
            row,
        )
        self.conn.commit()
        return row

    def list_notes(self, task_id: str) -> list[dict]:
        self.get_task(task_id)
        rows = self.conn.execute("SELECT * FROM task_notes WHERE task_id=? ORDER BY created_at", (task_id,))
        return [dict(row) for row in rows]

    def add_watcher(self, task_id: str, name: str) -> dict:
        """给任务登记一个关注人。任何状态都可以记，不改变任务状态。"""
        self.get_task(task_id)
        watcher = _normalize_watcher(name)
        current = self.list_watchers(task_id)
        if any(item["name"].casefold() == watcher.casefold() for item in current):
            raise DomainError("这个人已经在关注")
        if len(current) >= MAX_WATCHERS:
            raise DomainError("一个任务最多 8 个关注人")
        row = {
            "id": _id(),
            "task_id": task_id,
            "name": watcher,
            "created_at": _now(),
        }
        self.conn.execute(
            "INSERT INTO task_watchers (id,task_id,name,created_at) VALUES (:id,:task_id,:name,:created_at)",
            row,
        )
        self.conn.commit()
        return row

    def list_watchers(self, task_id: str) -> list[dict]:
        self.get_task(task_id)
        rows = self.conn.execute(
            "SELECT id, task_id, name, created_at FROM task_watchers WHERE task_id=? ORDER BY created_at",
            (task_id,),
        )
        return [dict(row) for row in rows]

    def add_link(self, task_id: str, url: str, title: str = "") -> dict:
        """登记链接或附件的地址和标题。不保存文件内容，也不改变任务状态。"""
        self.get_task(task_id)
        link_url, link_title = _normalize_link(url, title)
        current = self.list_links(task_id)
        if any(item["url"].casefold() == link_url.casefold() for item in current):
            raise DomainError("这个链接已经登记")
        if len(current) >= MAX_LINKS:
            raise DomainError("一个任务最多 8 个链接")
        row = {
            "id": _id(),
            "task_id": task_id,
            "title": link_title,
            "url": link_url,
            "created_at": _now(),
        }
        self.conn.execute(
            "INSERT INTO task_links (id,task_id,title,url,created_at) VALUES (:id,:task_id,:title,:url,:created_at)",
            row,
        )
        self.conn.commit()
        return row

    def list_links(self, task_id: str) -> list[dict]:
        self.get_task(task_id)
        rows = self.conn.execute(
            "SELECT id, task_id, title, url, created_at FROM task_links WHERE task_id=? ORDER BY created_at",
            (task_id,),
        )
        return [dict(row) for row in rows]

    def delete_task(self, task_id: str) -> dict:
        """软删除任务。只写入删除时间，不改变任务状态。"""
        task = self.get_task(task_id)
        if task.get("deleted_at"):
            raise DomainError("任务已经删除")
        self.conn.execute("UPDATE tasks SET deleted_at=? WHERE id=?", (_now(), task_id))
        self.conn.commit()
        return self.get_task(task_id)

    def restore_task(self, task_id: str) -> dict:
        """恢复软删除的任务。只清掉删除时间，不改变任务状态。"""
        task = self.get_task(task_id)
        if not task.get("deleted_at"):
            raise DomainError("任务还没有删除")
        self.conn.execute("UPDATE tasks SET deleted_at=NULL WHERE id=?", (task_id,))
        self.conn.commit()
        return self.get_task(task_id)

    def add_dependency(self, task_id: str, depends_on: str) -> dict:
        """登记一个前置任务编号。不改变任务状态。"""
        task = self.get_task(task_id)
        if task.get("deleted_at"):
            raise DomainError("已删除的任务不能登记依赖")
        other_id = str(depends_on or "").strip()
        if not other_id:
            raise DomainError("依赖的任务编号不能为空")
        if other_id == task_id:
            raise DomainError("任务不能依赖自己")
        other = self.get_task(other_id)
        if other.get("deleted_at"):
            raise DomainError("不能依赖已删除的任务")
        if other["project_id"] != task["project_id"]:
            raise DomainError("依赖必须属于同一个项目")
        current = self.list_dependencies(task_id)
        if any(item["depends_on"] == other_id for item in current):
            raise DomainError("这个依赖已经登记")
        if len(current) >= MAX_DEPENDENCIES:
            raise DomainError("一个任务最多 8 个依赖")
        if self._dependency_reaches(other_id, task_id):
            raise DomainError("依赖会形成环")
        row = {
            "id": _id(),
            "task_id": task_id,
            "depends_on": other_id,
            "created_at": _now(),
        }
        self.conn.execute(
            "INSERT INTO task_dependencies (id,task_id,depends_on,created_at) VALUES (:id,:task_id,:depends_on,:created_at)",
            row,
        )
        self.conn.commit()
        return row

    def list_dependencies(self, task_id: str) -> list[dict]:
        self.get_task(task_id)
        rows = self.conn.execute(
            "SELECT id, task_id, depends_on, created_at FROM task_dependencies WHERE task_id=? ORDER BY created_at",
            (task_id,),
        )
        return [dict(row) for row in rows]

    def _dependency_reaches(self, start_id: str, target_id: str) -> bool:
        # UNION visits each task only once, even in a diamond or legacy cycle.
        row = self.conn.execute(
            """WITH RECURSIVE reachable(id) AS (
                   SELECT ?
                   UNION
                   SELECT d.depends_on
                   FROM task_dependencies AS d JOIN reachable AS r ON d.task_id = r.id
               )
               SELECT 1 FROM reachable WHERE id = ? LIMIT 1""",
            (start_id, target_id),
        ).fetchone()
        return row is not None

    def get_task(self, task_id: str) -> dict:
        row = self.conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            raise DomainError("任务不存在")
        return _present_task(row)

    def transition(self, task_id: str, status: str, reason: str = "") -> dict:
        task = self.get_task(task_id)
        if task.get("deleted_at"):
            raise DomainError("已删除的任务不能改状态")
        if status not in TRANSITIONS.get(task["status"], set()):
            raise DomainError(f"不能从 {task['status']} 改为 {status}")
        if status == "running":
            self._ensure_no_overlap(task)
        if status == "blocked" and not str(reason).strip():
            raise DomainError("阻塞要写明原因")
        block_reason = str(reason).strip() if status == "blocked" else ""
        self.conn.execute(
            "UPDATE tasks SET status=?, block_reason=? WHERE id=?",
            (status, block_reason, task_id),
        )
        self.conn.commit()
        return self.get_task(task_id)

    def transition_many(self, task_ids, status: str, reason: str = "") -> list[dict]:
        """一次改多个任务的状态。任一任务不能改时，全部保持原状。"""
        if isinstance(task_ids, str) or not isinstance(task_ids, (list, tuple)):
            raise DomainError("任务编号必须是列表")
        cleaned = []
        seen = set()
        for item in task_ids:
            text = str(item or "").strip()
            if not text:
                raise DomainError("任务编号不能为空")
            if text in seen:
                raise DomainError("任务编号重复")
            seen.add(text)
            cleaned.append(text)
        if not cleaned:
            raise DomainError("至少要有一个任务")
        if len(cleaned) > MAX_BULK:
            raise DomainError("一次最多改 20 个任务")
        prepared = []
        for task_id in cleaned:
            task = self.get_task(task_id)
            if task.get("deleted_at"):
                raise DomainError("已删除的任务不能改状态")
            if status not in TRANSITIONS.get(task["status"], set()):
                raise DomainError(f"不能从 {task['status']} 改为 {status}")
            if status == "blocked" and not str(reason).strip():
                raise DomainError("阻塞要写明原因")
            prepared.append(task)
        if status == "running":
            for task in prepared:
                self._ensure_no_overlap(task)
            for index, left in enumerate(prepared):
                left_contract = self.get_contract(left["id"])
                if left_contract is None:
                    continue
                for right in prepared[index + 1 :]:
                    if left["project_id"] != right["project_id"]:
                        continue
                    right_contract = self.get_contract(right["id"])
                    if right_contract and _ranges_overlap(left_contract["touches"], right_contract["touches"]):
                        raise DomainError("改动范围与正在执行的任务重叠")
        block_reason = str(reason).strip() if status == "blocked" else ""
        for task in prepared:
            self.conn.execute(
                "UPDATE tasks SET status=?, block_reason=? WHERE id=?",
                (status, block_reason, task["id"]),
            )
        self.conn.commit()
        return [self.get_task(task["id"]) for task in prepared]

    def split_task(self, task_id: str, titles: list[str]) -> list[dict]:
        parent = self.get_task(task_id)
        if parent["status"] == "accepted":
            raise DomainError("已验收的任务不能再拆分")
        cleaned = [t.strip() for t in titles if t and t.strip()]
        if not cleaned:
            raise DomainError("至少要有一个子任务标题")
        return [self.create_task(parent["project_id"], title, "", parent["id"]) for title in cleaned]

    def add_knowledge(self, project_id: str, kind: str, title: str, body: str, source: str) -> dict:
        self.get_project(project_id)
        if kind not in KNOWLEDGE_KINDS:
            raise DomainError("知识类型必须是 spec、decision、constraint 或 note")
        if not title.strip() or not body.strip() or not source.strip():
            raise DomainError("知识要有标题、正文和来源")
        row = {
            "id": _id(),
            "project_id": project_id,
            "kind": kind,
            "title": title.strip(),
            "body": body.strip(),
            "source": source.strip(),
            "created_at": _now(),
        }
        self.conn.execute(
            "INSERT INTO knowledge VALUES (:id,:project_id,:kind,:title,:body,:source,:created_at)", row
        )
        self.conn.commit()
        return row

    def list_knowledge(self, project_id: str) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM knowledge WHERE project_id=? ORDER BY created_at", (project_id,))
        return [dict(r) for r in rows]

    def save_scan(self, project_id: str, payload: dict) -> dict:
        self.get_project(project_id)
        row = {"id": _id(), "project_id": project_id, "payload_json": json.dumps(payload, ensure_ascii=False), "created_at": _now()}
        self.conn.execute("INSERT INTO scans VALUES (:id,:project_id,:payload_json,:created_at)", row)
        self.conn.commit()
        row["payload"] = payload
        return row

    def latest_scan(self, project_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM scans WHERE project_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1", (project_id,)
        ).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["payload"] = json.loads(data.pop("payload_json"))
        return data

    def add_execution(self, task_id: str, status: str, log: str) -> dict:
        task = self.get_task(task_id)
        if task["status"] not in {"ready", "running", "review"}:
            raise DomainError("只有 ready、running 或 review 的任务可以记执行记录")
        if status not in {"recorded", "failed"}:
            raise DomainError("执行状态只能是 recorded 或 failed")
        instruction = build_instruction(self, task)
        row = {
            "id": _id(),
            "task_id": task_id,
            "instruction": instruction,
            "status": status,
            "log": log.strip(),
            "created_at": _now(),
        }
        self.conn.execute(
            "INSERT INTO executions VALUES (:id,:task_id,:instruction,:status,:log,:created_at)", row
        )
        self.conn.commit()
        return row

    def add_diff(self, task_id: str, summary: str, files: list[str]) -> dict:
        task = self.get_task(task_id)
        if task["status"] not in {"running", "review"}:
            raise DomainError("只有执行中或审查中的任务可以记 Diff")
        if not summary.strip():
            raise DomainError("Diff 摘要不能为空")
        cleaned = []
        for item in files:
            path = str(item).strip().replace("\\", "/")
            if not path or path.startswith("/") or ".." in path.split("/"):
                raise DomainError("Diff 路径必须是工作区内的相对路径")
            if _sensitive(path):
                raise DomainError("Diff 不能记录密钥或 Git 文件")
            cleaned.append(path)
        row = {
            "id": _id(),
            "task_id": task_id,
            "summary": summary.strip(),
            "files_json": json.dumps(cleaned, ensure_ascii=False),
            "created_at": _now(),
        }
        self.conn.execute("INSERT INTO diffs VALUES (:id,:task_id,:summary,:files_json,:created_at)", row)
        self.conn.commit()
        row["files"] = cleaned
        return row

    def add_test_run(self, task_id: str, passed: int, failed: int, summary: str) -> dict:
        task = self.get_task(task_id)
        if task["status"] not in {"running", "review"}:
            raise DomainError("只有执行中或审查中的任务可以记测试")
        if passed < 0 or failed < 0:
            raise DomainError("测试数量不能为负")
        row = {
            "id": _id(),
            "task_id": task_id,
            "passed": passed,
            "failed": failed,
            "summary": summary.strip(),
            "created_at": _now(),
        }
        self.conn.execute(
            "INSERT INTO test_runs VALUES (:id,:task_id,:passed,:failed,:summary,:created_at)", row
        )
        self.conn.commit()
        return row

    def add_review(self, task_id: str, findings: str, risk: str, accepted: bool) -> dict:
        task = self.get_task(task_id)
        if task["status"] != "review":
            raise DomainError("只有审查中的任务可以记审查结论")
        if risk not in RISKS:
            raise DomainError("风险必须是 info、low、medium 或 high")
        if not findings.strip():
            raise DomainError("审查结论不能为空")
        if accepted and risk == "high":
            raise DomainError("高风险审查不能直接验收")
        if accepted:
            open_children = self.conn.execute(
                "SELECT COUNT(*) FROM tasks WHERE parent_id=? AND status!='accepted'", (task_id,)
            ).fetchone()[0]
            if open_children:
                raise DomainError("还有子任务没有验收")
            self._enforce_contract(task_id)
        row = {
            "id": _id(),
            "task_id": task_id,
            "findings": findings.strip(),
            "risk": risk,
            "accepted": 1 if accepted else 0,
            "created_at": _now(),
        }
        self.conn.execute(
            "INSERT INTO reviews VALUES (:id,:task_id,:findings,:risk,:accepted,:created_at)", row
        )
        if accepted:
            self.conn.execute("UPDATE tasks SET status='accepted' WHERE id=?", (task_id,))
        self.conn.commit()
        return row

    def set_contract(self, task_id: str, acceptance: list[str], touches: list[str]) -> dict:
        """验收标准和允许改动的路径。没有这份约定时，仍按原来的审查流程验收。"""
        self.get_task(task_id)
        criteria = [item.strip() for item in acceptance if item and str(item).strip()]
        paths = []
        for item in touches:
            path = str(item).strip().replace("\\", "/")
            if not path or path.startswith("/") or ".." in path.split("/"):
                raise DomainError("改动范围必须是相对路径，不能包含 ..")
            if _sensitive(path):
                raise DomainError("改动范围不能包含密钥文件或 Git 目录")
            paths.append(path)
        if not criteria or not paths:
            raise DomainError("验收需要至少一条标准和一个改动范围")
        self.conn.execute(
            """
            INSERT INTO contracts (task_id, acceptance_json, touches_json)
            VALUES (?, ?, ?)
            ON CONFLICT(task_id) DO UPDATE SET
              acceptance_json=excluded.acceptance_json,
              touches_json=excluded.touches_json
            """,
            (task_id, json.dumps(criteria, ensure_ascii=False), json.dumps(paths, ensure_ascii=False)),
        )
        self.conn.commit()
        return {"acceptance": criteria, "touches": paths}

    def conflicts(self, project_id: str) -> list[dict]:
        """列出仍在进行、且声明路径重叠的任务。没有约定的任务不参与比较。"""
        self.get_project(project_id)
        active = [
            task
            for task in self.list_tasks(project_id)
            if task["status"] in {"ready", "running", "review"}
        ]
        found = []
        for index, left in enumerate(active):
            left_contract = self.get_contract(left["id"])
            if left_contract is None:
                continue
            for right in active[index + 1 :]:
                right_contract = self.get_contract(right["id"])
                if right_contract and _ranges_overlap(left_contract["touches"], right_contract["touches"]):
                    found.append({"tasks": [left["id"], right["id"]], "status": "overlap"})
        return found

    def _ensure_no_overlap(self, task: dict) -> None:
        contract = self.get_contract(task["id"])
        if contract is None:
            return
        for other in self.list_tasks(task["project_id"]):
            if other["id"] == task["id"] or other["status"] not in {"running", "review"}:
                continue
            other_contract = self.get_contract(other["id"])
            if other_contract and _ranges_overlap(contract["touches"], other_contract["touches"]):
                raise DomainError("改动范围与正在执行的任务重叠")

    def get_contract(self, task_id: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM contracts WHERE task_id=?", (task_id,)).fetchone()
        if row is None:
            return None
        return {
            "acceptance": json.loads(row["acceptance_json"]),
            "touches": json.loads(row["touches_json"]),
        }

    def _enforce_contract(self, task_id: str) -> None:
        contract = self.get_contract(task_id)
        if contract is None:
            return
        diffs = self.conn.execute(
            "SELECT files_json FROM diffs WHERE task_id=? ORDER BY created_at", (task_id,)
        ).fetchall()
        files = [path for diff in diffs for path in json.loads(diff["files_json"])]
        if not files:
            raise DomainError("写了验收范围时，必须先记录 Diff")
        sensitive = [path for path in files if _sensitive(path)]
        if sensitive:
            raise DomainError("Diff 包含密钥或 Git 文件，不能验收")
        outside = [path for path in files if not _within(path, contract["touches"])]
        if outside:
            raise DomainError("Diff 超出声明的改动范围")
        tests = self.conn.execute(
            "SELECT failed FROM test_runs WHERE task_id=? ORDER BY created_at DESC LIMIT 1", (task_id,)
        ).fetchone()
        if tests is None or tests["failed"] != 0:
            raise DomainError("最近一次测试还有失败，不能验收")

    def dashboard(self) -> dict:
        project_count = self.conn.execute(
            "SELECT count(*) FROM projects WHERE coalesce(archived_at, '') = ''"
        ).fetchone()[0]
        visible_tasks = (
            " FROM tasks t JOIN projects p ON p.id=t.project_id"
            " WHERE coalesce(p.archived_at, '')='' AND coalesce(t.deleted_at, '')=''"
        )
        by_status = {name: 0 for name in TRANSITIONS}
        for status, count in self.conn.execute(
            "SELECT t.status, count(*)" + visible_tasks + " GROUP BY t.status"
        ):
            by_status[status] = count
        blocked_rows = self.conn.execute(
            "SELECT t.id, t.title, t.block_reason, t.priority, t.created_at"
            + visible_tasks + " AND t.status='blocked'"
        )
        executions = self.conn.execute("SELECT COUNT(*) FROM executions").fetchone()[0]
        failed = self.conn.execute("SELECT COUNT(*) FROM executions WHERE status='failed'").fetchone()[0]
        open_risks = self.conn.execute(
            "SELECT COUNT(*) FROM reviews WHERE accepted=0 AND risk IN ('medium','high')"
        ).fetchone()[0]
        blocked = [
            {"id": task["id"], "title": task["title"], "reason": task.get("block_reason") or ""}
            for task in sorted((dict(row) for row in blocked_rows), key=_priority_key)
        ]
        return {
            "project_count": project_count,
            "task_count": sum(by_status.values()),
            "tasks_by_status": by_status,
            "execution_count": executions,
            "failed_execution_count": failed,
            "open_risk_count": open_risks,
            "blocked_tasks": blocked,
        }


def scan_directory(root: Path, base: Path, limit: int = 5000) -> dict:
    root = root.resolve()
    base = base.resolve()
    if not root.is_relative_to(base):
        raise DomainError("扫描路径必须位于允许的工作区之内")
    if not root.is_dir():
        raise DomainError("扫描路径不是目录")
    languages: dict[str, int] = {}
    modules: dict[str, int] = {}
    files = 0
    for directory, dirs, names in os.walk(root, followlinks=False):
        # Prune before descending: large vendor/build trees must not be enumerated.
        dirs[:] = [name for name in dirs if name not in SKIP_DIRS]
        for name in names:
            if name in SKIP_DIRS:
                continue
            path = Path(directory) / name
            if not path.is_file():
                continue
            files += 1
            if files > limit:
                raise DomainError(f"文件数超过 {limit}，请缩小扫描目录")
            lang = LANGS.get(path.suffix.lower())
            if lang:
                languages[lang] = languages.get(lang, 0) + 1
            relative = path.relative_to(root)
            top = relative.parts[0] if len(relative.parts) > 1 else "(root)"
            modules[top] = modules.get(top, 0) + 1
    return {
        "root": str(root),
        "file_count": files,
        "languages": dict(sorted(languages.items())),
        "modules": dict(sorted(modules.items())),
    }


def build_instruction(store: Store, task: dict) -> str:
    project = store.get_project(task["project_id"])
    knowledge = store.list_knowledge(task["project_id"])
    constraints = [item for item in knowledge if item["kind"] in {"constraint", "decision", "spec"}]
    lines = [
        f"项目：{project['name']}",
        f"说明：{project['description']}",
        f"任务：{task['title']}",
        f"任务说明：{task['description'] or '无'}",
        "要求：人负责验收。不要改无关代码，不要提交密钥。完成后写明改了什么、怎么测试。",
    ]
    if constraints:
        lines.append("项目知识：")
        for item in constraints:
            lines.append(f"- [{item['kind']}] {item['title']}（来源 {item['source']}）：{item['body']}")
    contract = store.get_contract(task["id"])
    if contract:
        lines.append("验收标准：")
        for item in contract["acceptance"]:
            lines.append(f"- {item}")
        lines.append("只允许改动这些路径：" + ", ".join(contract["touches"]))
    return "\n".join(lines)


def _present_task(row) -> dict:
    data = dict(row)
    raw = data.pop("tags_json", "[]")
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else list(raw or [])
    except json.JSONDecodeError:
        parsed = []
    data["tags"] = [str(item) for item in parsed] if isinstance(parsed, list) else []
    data["estimate_hours"] = _present_estimate(data.get("estimate_hours"))
    return data


def _normalize_tags(value) -> list[str]:
    """去掉空白、按小写去重。空列表表示没有标签。"""
    if value is None:
        return []
    if isinstance(value, str) or not isinstance(value, (list, tuple)):
        raise DomainError("标签必须是列表")
    cleaned = []
    seen = set()
    for item in value:
        text = str(item).strip().casefold()
        if not text:
            raise DomainError("标签不能为空")
        if TAG_RE.fullmatch(text) is None:
            raise DomainError("标签只能是 1 到 32 个字母、数字、下划线或连字符")
        if text in seen:
            continue
        if len(cleaned) >= MAX_TAGS:
            raise DomainError("一个任务最多 8 个标签")
        seen.add(text)
        cleaned.append(text)
    return cleaned


def _present_estimate(value) -> int | float | None:
    if value is None:
        return None
    number = float(value)
    if number == int(number):
        return int(number)
    return round(number, 2)


def _normalize_estimate(value) -> float | None:
    """空白表示还没估。大于 0 且不超过 200，最多两位小数。"""
    if value is None:
        return None
    if isinstance(value, bool):
        raise DomainError("预计工时必须是大于 0、不超过 200 的数字")
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            raise DomainError("预计工时必须是大于 0、不超过 200 的数字") from None
    elif isinstance(value, (int, float)):
        number = value
    else:
        raise DomainError("预计工时必须是大于 0、不超过 200 的数字")
    if not (0 < number <= 200):
        raise DomainError("预计工时必须是大于 0、不超过 200 的数字")
    scaled = round(number * 100)
    if scaled == 0 or abs(number * 100 - scaled) > 1e-6:
        raise DomainError("预计工时最多两位小数")
    return scaled / 100


def _normalize_link(url: str | None, title: str | None) -> tuple[str, str]:
    """只保留 http 或 https 地址和可选标题，不接收文件内容。"""
    text = str(url or "").strip()
    if not text:
        raise DomainError("链接地址不能为空")
    if len(text) > 500 or re.fullmatch(r"https?://\S+", text, flags=re.IGNORECASE) is None:
        raise DomainError("链接地址必须是 http 或 https，且不超过 500 个字符")
    name = str(title or "").strip()
    if len(name) > MAX_LINK_TITLE:
        raise DomainError("链接标题最多 80 个字符")
    return text, name


def _normalize_watcher(value: str | None) -> str:
    """关注人不能为空，格式和负责人相同。"""
    text = str(value or "").strip()
    if not text:
        raise DomainError("关注人不能为空")
    if ASSIGNEE_RE.fullmatch(text) is None:
        raise DomainError("关注人只能是 1 到 64 个字母、数字、下划线、点或连字符")
    return text


def _normalize_assignee(value: str | None) -> str:
    """空白表示还没有负责人。其余只保留去掉首尾空白后的原文。"""
    text = str(value or "").strip()
    if not text:
        return ""
    if ASSIGNEE_RE.fullmatch(text) is None:
        raise DomainError("负责人只能是 1 到 64 个字母、数字、下划线、点或连字符")
    return text


def _normalize_assignee_filter(value: str | None) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    if ASSIGNEE_RE.fullmatch(text) is None:
        raise DomainError("负责人只能是 1 到 64 个字母、数字、下划线、点或连字符")
    return text.casefold()


def _normalize_tag_filter(value: str | None) -> str | None:
    text = str(value or "").strip().casefold()
    if not text:
        return None
    if TAG_RE.fullmatch(text) is None:
        raise DomainError("标签只能是 1 到 32 个字母、数字、下划线或连字符")
    return text


def _normalize_due_date(value: str | None) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        raise DomainError("截止日期必须是 YYYY-MM-DD")
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        raise DomainError("截止日期必须是 YYYY-MM-DD") from None
    return text


def _normalize_due_within(value) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise DomainError("即将到期的天数必须是 0 到 30 的整数")
    if value < 0 or value > 30:
        raise DomainError("即将到期的天数必须是 0 到 30 的整数")
    return value


def _is_overdue(task: dict, today: str) -> bool:
    """截止日期早于今天（UTC）且尚未验收。当天到期不算过期，没有日期的任务也不算。"""
    due = task.get("due_date") or ""
    return bool(due) and due < today and task.get("status") != "accepted"


def _priority_key(task: dict) -> tuple:
    rank = PRIORITY_RANK.get(task.get("priority") or "medium", 1)
    return (rank, task.get("created_at") or "", task.get("id") or "")


def _task_matches(task: dict, needle: str) -> bool:
    haystack = "\n".join(
        [
            task.get("title") or "",
            task.get("description") or "",
            task.get("block_reason") or "",
            " ".join(task.get("tags") or []),
            task.get("assignee") or "",
        ]
    )
    return needle in haystack.casefold()


def _sensitive(path: str) -> bool:
    normal = path.replace("\\", "/")
    name = normal.split("/")[-1]
    return (
        name in {".env", ".git", "id_rsa"}
        or name.endswith((".pem", ".key"))
        or "/.git/" in f"/{normal}/"
        or normal.startswith(".git/")
    )


def _repo_path(path: str) -> str:
    normal = path.replace("\\", "/")
    while normal.startswith("./"):
        normal = normal[2:]
    return normal


def _ranges_overlap(left: list[str], right: list[str]) -> bool:
    for one in left:
        one_path = _repo_path(one).rstrip("/")
        for other in right:
            other_path = _repo_path(other).rstrip("/")
            if one_path == other_path or one_path.startswith(other_path + "/") or other_path.startswith(one_path + "/"):
                return True
    return False


def _within(path: str, touches: list[str]) -> bool:
    normal = _repo_path(path)
    for touch in touches:
        prefix = _repo_path(touch).rstrip("/")
        if normal == prefix or normal.startswith(prefix + "/"):
            return True
    return False


def import_github_issues(store: Store, project_id: str, issues: list[dict], token_present: bool) -> list[dict]:
    """导入 GitHub Issue。没有 Token 时不访问外部服务，也不覆盖本地任务。"""
    if not token_present:
        raise DomainError("没有 Token，本地任务仍可使用")
    # Read marker candidates only. The first line is the exact identity;
    # body mentions, other projects and soft-deleted tasks are not matches.
    rows = store.conn.execute(
        "SELECT description FROM tasks WHERE project_id=?"
        " AND coalesce(deleted_at, '')='' AND description LIKE 'github:%'",
        (project_id,),
    )
    markers = {row["description"].partition("\n")[0] for row in rows}
    created = []
    for issue in issues:
        number = int(issue["number"])
        marker = f"github:{number}"
        if marker in markers:
            continue
        title = _redact_secrets(f"[GitHub #{number}] {str(issue.get('title') or '').strip()}")
        body = _redact_secrets(str(issue.get("body") or ""))
        task = store.create_task(project_id, title, f"{marker}\n{body}")
        created.append(task)
        markers.add(marker)
    return created


def run_agent(store: Store, task_id: str, workspace: Path, base: Path, runner) -> dict:
    """只允许在独立工作区里调用执行器，不直接使用默认工作区。"""
    workspace = workspace.resolve()
    base = base.resolve()
    if not workspace.is_relative_to(base) or workspace == base:
        raise DomainError("执行目录必须是独立工作区，不能使用默认工作区或其外部路径")
    task = store.get_task(task_id)
    if task["status"] == "ready":
        store.transition(task_id, "running")
    try:
        log = str(runner(workspace))
        status = "recorded"
    except Exception as exc:
        log = str(exc)
        status = "failed"
    return store.add_execution(task_id, status, log)


def _redact_secrets(text: str) -> str:
    text = re.sub(r"ghp_[A-Za-z0-9]{20,}", "[REDACTED_TOKEN]", text)
    text = re.sub(r"github_pat_[A-Za-z0-9_]+", "[REDACTED_TOKEN]", text)
    return text
