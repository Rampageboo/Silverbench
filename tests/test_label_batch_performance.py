import json

import pytest

from backend.path_access import PathAccess
from backend.service import BackendService
from backend.workspace_layout import create_workspace


def test_batch_resolves_root_once_and_returns_missing_as_empty(tmp_path, monkeypatch):
    workspace = create_workspace(tmp_path / "workspace")
    label = workspace.image_label_file("known.png")
    label.write_text("0 .5 .5 .2 .2\n")
    known = workspace.relative(label)
    missing = workspace.relative(workspace.image_label_file("missing.png"))
    access = PathAccess([workspace.root])
    service = BackendService(access, tmp_path / "scratch")
    checks = []
    require = access.require_path

    def counted(path):
        checks.append(path)
        return require(path)

    monkeypatch.setattr(access, "require_path", counted)
    payload = service.call("readLabelTextsBatch", [str(workspace.root), json.dumps([known, missing])])
    assert json.loads(payload) == {known: "0 .5 .5 .2 .2\n", missing: ""}
    assert checks == [str(workspace.root)]


def test_optimized_read_batch_still_blocks_an_escaping_child(tmp_path):
    workspace = create_workspace(tmp_path / "workspace")
    outside = tmp_path / "outside.txt"
    outside.write_text("private")
    service = BackendService(PathAccess([workspace.root]), tmp_path / "scratch")
    with pytest.raises(ValueError, match="escapes dataset root"):
        service.call("readLabelTextsBatch", [str(workspace.root), json.dumps(["../outside.txt"])])
    with pytest.raises(PermissionError, match="not selected"):
        service.call("readLabelTextsBatch", [str(tmp_path), json.dumps(["outside.txt"])])
