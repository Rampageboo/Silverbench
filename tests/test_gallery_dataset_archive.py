import threading

from PIL import Image
import pytest

from backend import gallery_dataset_archive as archive
from backend.gallery_library import GalleryError, GalleryLibrary, _digest


@pytest.mark.parametrize("change", [None, "pixels", "expression", "caption"])
def test_restore_publishes_only_verified_image_caption_pairs(tmp_path, monkeypatch, change):
    library = GalleryLibrary(tmp_path / "gallery", autostart=False)
    package = tmp_path / "archive"
    package.mkdir()
    model = package / "source.blend"
    model.write_bytes(b"frozen asset")
    shot = "strike-close"
    image = Image.new("RGBA", (4, 3), (20, 40, 60, 127))
    original = tmp_path / "original.png"
    image.save(original)
    captions = {"noobai": "eldreda, smile\n", "anima": "eldreda, smiling\n"}
    expression = {"face": {"smile": .5}}
    row = {
        "id": shot, "file": shot + ".png", "pixelHash": archive.pixel_hash(original),
        "captions": captions.copy(), "captionHashes": {form: archive.text_hash(text) for form, text in captions.items()},
        "shot": {"expression": "from action", "expressionState": expression, "rendered_parts": {}},
    }
    if change == "caption":
        row["captions"]["anima"] = "changed\n"
    archive.write_json(package / archive.ARCHIVE, {
        "format": archive.FORMAT, "renderer": archive.renderer_files(), "blender": {"version": "test"},
        "setup": {"toon": False}, "cape": None, "inputs": {"source.blend": _digest(model)}, "shots": [row],
    })

    def render(blender, request, *args, **kwargs):
        from pathlib import Path

        output = Path(request["output"])
        if change == "pixels":
            image.putpixel((0, 0), (20, 40, 60, 128))
        image.save(output / row["file"])
        archive.write_json(output / "rendered.json", {row["file"]: {
            "expression": "from action",
            "expressionState": {"face": {"smile": .6}} if change == "expression" else expression,
            "renderedParts": {},
        }})

    monkeypatch.setattr(archive.renderer, "_blender", lambda: "blender")
    monkeypatch.setattr(archive, "run_blender", render)
    output = tmp_path / "restored"
    request = {"archiveFolder": str(package), "outputFolder": str(output)}
    kwargs = {"on_progress": None, "cancelled": threading.Event()}
    if change == "caption":
        with pytest.raises(GalleryError, match="caption checksum failed"):
            archive.restore(library, request, **kwargs)
    else:
        result = archive.restore(library, request, **kwargs)
        assert result["verified"] is (change is None)
    if change is None:
        for form, text in captions.items():
            assert (output / form / (shot + ".txt")).read_bytes() == text.encode()
            assert archive.pixel_hash(output / form / row["file"]) == row["pixelHash"]
    else:
        assert not output.exists()
