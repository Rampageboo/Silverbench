from backend.dataset_export import export_dataset, preview_image_detection_export
from backend.image_status import upsert_status_rows
from backend.workspace_layout import create_workspace


def test_detection_preflight_is_read_only_and_matches_export_for_the_same_scope(tmp_path):
    layout = create_workspace(tmp_path / "project")
    labels = {"a": "0 .5 .5 .2 .2\n", "b": "", "c": None, "d": "", "e": "bad label"}
    for stem, text in labels.items():
        filename = f"{stem}.png"
        (layout.media / filename).write_bytes(b"fixture")
        if text is not None:
            layout.image_label_file(filename).write_text(text, encoding="utf-8")
        upsert_status_rows(layout, {"filename": filename, "detect_enabled": True, "reviewed": stem in ("b", "c")})
    before = {p.relative_to(layout.root): p.read_bytes() for p in layout.root.rglob("*") if p.is_file()}
    preview = preview_image_detection_export(layout)
    assert {key: n for key, n in preview.items() if key not in ("issues", "examples", "problems")} == {
        "annotated": 1, "negative": 1, "missing": 1, "unreviewedEmpty": 1, "invalid": 1, "total": 5,
    }
    assert preview["issues"][0].startswith("e.png:")
    assert preview["examples"] == {"missing": ["c.png"], "unreviewedEmpty": ["d.png"]}
    assert preview_image_detection_export(layout, ["d.png"])["examples"] == {
        "missing": [], "unreviewedEmpty": ["d.png"],
    }
    assert {p.relative_to(layout.root): p.read_bytes() for p in layout.root.rglob("*") if p.is_file()} == before
    subset = [f"{stem}.png" for stem in "abcd"]
    scoped = preview_image_detection_export(layout, subset)
    assert scoped["problems"] == [
        {"filename": "c.png", "status": "missing"},
        {"filename": "d.png", "status": "unreviewedEmpty"},
    ]
    assert preview["problems"][-1]["status"] == "invalid"
    assert preview["problems"][-1]["detail"] in preview["issues"][0]
    result = export_dataset(layout, filenames=subset, include_videos=False)
    assert result["detectImages"] == scoped["annotated"] + scoped["negative"] == 2
    assert result["detectSkipped"] == scoped["missing"] + scoped["unreviewedEmpty"] == 2
