from opendevmate.service import Store


def test_activity_export_is_project_scoped_and_uses_constant_selects():
    store = Store(":memory:")
    project = store.create_project("demo", "activity report")
    other = store.create_project("other", "unrelated")
    foreign = store.create_task(other["id"], "foreign", "")
    store.add_note(foreign["id"], "other project")
    notes = []
    for i in range(14):
        task = store.create_task(project["id"], f"task {i}", "")
        if i % 2:
            notes.append(store.add_note(task["id"], "sample"))
    # Force a timestamp tie: the API guarantees a deterministic id tie-break.
    store.conn.execute("UPDATE task_notes SET created_at='2026-01-01'")
    store.conn.commit()
    seen = []
    store.conn.set_trace_callback(seen.append)
    try:
        result = store.export_activity(project["id"])
    finally:
        store.conn.set_trace_callback(None)
    assert [n["id"] for n in result["notes"]] == sorted(n["id"] for n in notes)
    selects = [sql for sql in seen if sql.lstrip().upper().startswith("SELECT")]
    assert len(selects) <= 2  # One existence check and one read, regardless of task count.
