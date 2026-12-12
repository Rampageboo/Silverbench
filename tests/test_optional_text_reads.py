from pathlib import Path

import pytest

from backend.path_access import PathAccess
from backend.service import BackendService


@pytest.mark.parametrize("relative", ["labels/autolabel-runs.json", "labels/proposals/sample.png.json"])
def test_optional_read_accepts_missing_file_without_creating_it(tmp_path, relative):
    service = BackendService(PathAccess([tmp_path]), tmp_path)
    args = [str(tmp_path), relative]
    assert service.call("readTextFile", [*args, True]) == ""
    assert not (tmp_path / "labels").exists()

    with pytest.raises(FileNotFoundError):
        service.call("readTextFile", args)
    with pytest.raises(FileNotFoundError):
        service.call("readTextFile", [*args, False])


def test_optional_read_preserves_text_and_nonmissing_errors(tmp_path, monkeypatch):
    service = BackendService(PathAccess([tmp_path]), tmp_path)
    path = tmp_path / "registry.json"
    path.write_text('{"keys":["done"]}', encoding="utf-8")
    args = [str(tmp_path), path.name, True]
    assert service.call("readTextFile", args) == '{"keys":["done"]}'

    def deny_read(*args, **kwargs):
        raise PermissionError("access denied")

    monkeypatch.setattr(Path, "read_text", deny_read)
    with pytest.raises(PermissionError, match="access denied"):
        service.call("readTextFile", args)


def test_optional_read_requires_authorized_root_and_child_path(tmp_path):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    service = BackendService(PathAccess([allowed]), tmp_path)
    with pytest.raises(PermissionError):
        service.call("readTextFile", [str(tmp_path), "missing.json", True])
    with pytest.raises(ValueError, match="escapes dataset root"):
        service.call("readTextFile", [str(allowed), "../missing.json", True])
