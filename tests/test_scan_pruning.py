import os
from pathlib import Path

from opendevmate.service import scan_directory


def test_scan_prunes_ignored_subtrees_before_visiting(tmp_path, monkeypatch):
    source = tmp_path / "app"
    ignored = source / "node_modules"
    (ignored / "dep").mkdir(parents=True)
    (ignored / "dep" / "asset.js").write_text("1")
    (source / "keep.py").write_text("pass")
    (tmp_path / "root.go").write_text("package main")
    scanned = []
    real_scandir = os.scandir

    def track(path):
        scanned.append(Path(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", track)
    result = scan_directory(tmp_path, tmp_path, limit=2)
    assert result["file_count"] == 2
    assert result["modules"] == {"(root)": 1, "app": 1}
    assert result["languages"] == {"Go": 1, "Python": 1}
    assert source in scanned
    assert not any(path.is_relative_to(ignored) for path in scanned)
