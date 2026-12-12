import os

from backend.image_pool import list_media_images
from backend.image_pool_cleanup import find_image_pool_duplicates
from backend.workspace_layout import create_workspace


def test_scandir_keeps_media_filter_and_sort_rules(tmp_path):
    layout = create_workspace(tmp_path / "workspace")
    names = ["Caps.PNG", "alpha.jpeg", "z.jpg"]
    for name in names + ["ignore.txt"]:
        (layout.media / name).write_bytes(b"image")
    (layout.media / "not-a-file.png").mkdir()
    assert list_media_images(layout) == sorted(names, key=os.path.normcase)


def test_duplicate_plan_checks_same_stem_in_other_content_group(tmp_path):
    layout = create_workspace(tmp_path / "workspace")
    (layout.media / "subject.png").write_bytes(b"duplicate")
    (layout.media / "twin.png").write_bytes(b"duplicate")
    (layout.media / "SUBJECT.jpg").write_bytes(b"totally different")
    plan = find_image_pool_duplicates(layout)
    assert plan["groupCount"] == 1 and plan["duplicateFiles"] == 0
    assert plan["groups"][0]["conflict"]
    assert plan["groups"][0]["remove"] == []
    assert find_image_pool_duplicates(layout)["planId"] == plan["planId"]
