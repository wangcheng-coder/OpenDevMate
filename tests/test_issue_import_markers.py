from opendevmate.service import Store, import_github_issues


def test_import_deduplicates_visible_first_line_markers_per_project(monkeypatch):
    store = Store()
    project = store.create_project("first", "demo")["id"]
    other = store.create_project("second", "demo")["id"]
    store.create_task(project, "existing", "github:10\nprior")
    store.create_task(project, "mention", "discuss\ngithub:11")
    store.create_task(other, "elsewhere", "github:12")
    deleted = store.create_task(project, "old", "github:13")
    store.delete_task(deleted["id"])
    # No decoding/sorting full task records to build the marker index.
    def unexpected(*args, **kwargs):
        raise AssertionError("issue import scanned full task objects")
    monkeypatch.setattr(store, "list_tasks", unexpected)
    result = import_github_issues(store, project, [
        {"number": n, "title": str(n)} for n in (10, 11, 11, 12, 13, 1)
    ], True)
    assert [row["description"].splitlines()[0] for row in result] == [
        "github:11", "github:12", "github:13", "github:1",
    ]
