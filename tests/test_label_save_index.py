from backend import label_store
from backend.workspace_layout import create_workspace


def test_label_save_checks_directory_once_and_returns_the_saved_snapshot(tmp_path, monkeypatch):
    layout = create_workspace(tmp_path / "workspace")
    (layout.media / "sample.png").write_bytes(b"image")
    check = label_store.image_label_candidates
    calls = []

    def counted(layout, stems):
        calls.append(stems)
        return check(layout, stems)

    monkeypatch.setattr(label_store, "image_label_candidates", counted)
    result = label_store.write_label(layout, "sample.png", "0 .5 .5 .2 .2\n", None)
    assert calls == [{"sample"}]
    assert result["exists"] and result["version"]
    assert label_store.read_label(layout, "sample.png") == result
