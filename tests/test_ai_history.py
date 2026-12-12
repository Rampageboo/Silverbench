import json
import sqlite3
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.ai_review import AiReviewService
from backend_api.ai_review import create_router


def seed_passive_ledger(path: Path, data):
    def make(row_id, record, status, provider):
        return (row_id, "2026-12", "fixed", provider, "offline-model", 0.01, 0.01, status, json.dumps(record))

    with sqlite3.connect(path) as db:
        # Pre-upgrade releases do not have resource history indexes.
        db.execute("""CREATE TABLE requests (
            id TEXT PRIMARY KEY, month TEXT, batch TEXT, provider TEXT, model TEXT,
            reserved REAL, charged REAL, status TEXT, record TEXT)""")
        db.executemany("INSERT INTO requests VALUES (?,?,?,?,?,?,?,?,?)", [make(*values) for values in data])


def test_existing_reviews_open_even_after_250_newer_global_ledger_records(tmp_path):
    workspace = str(tmp_path / "workspace & clips")
    another = str(tmp_path / "other")
    filename = "a&1.png"
    box = {"workspace_root": workspace, "filename": filename, "task": "box_review", "result": {"objects": []}}
    cap = {"workspace_root": "", "filename": filename, "task": "gallery_caption", "asset_id": "wanted",
           "result": {"caption": "saved caption"}}
    seed_passive_ledger(tmp_path / "ai-review.sqlite", [
        ("box-old", box, "completed", "openai"),
        ("caption-old", cap, "completed", "claude"),
        ("box-new", box, "completed", "openai"),
        ("caption-new", cap, "completed", "claude"),
        ("box-other", {**box, "workspace_root": another}, "completed", "openai"),
        ("decisions", box, "completed", "openai_decisions"),
        ("not-done", box, "reserved", "openai"),
        *((f"noise-{i}", {**cap, "asset_id": f"other-{i}"}, "completed", "claude") for i in range(250)),
    ])

    def forbidden(*args):
        raise AssertionError("Resource history must not call an external provider")

    service = AiReviewService(tmp_path, sender=forbidden, key_reader=forbidden)

    def authorize(root):
        if Path(root).resolve() != Path(workspace).resolve():
            raise PermissionError("workspace not open")

    app = FastAPI()
    app.include_router(create_router(service, authorize))
    with TestClient(app) as client:
        assert "box-old" not in {row["id"] for row in client.get("/api/ai/ledger?limit=200").json()["requests"]}
        params = {"workspace_root": workspace, "filename": filename, "limit": 1}
        first = client.get("/api/ai/history/box-reviews", params=params).json()
        assert [row["id"] for row in first["requests"]] == ["box-new"]
        second = client.get("/api/ai/history/box-reviews", params={**params, "before": first["next_before"]}).json()
        assert [row["id"] for row in second["requests"]] == ["box-old"]
        assert second["next_before"] is None
        assert client.get("/api/ai/history/box-reviews", params={**params, "workspace_root": another}).status_code == 403
        caps = client.get("/api/ai/history/captions", params={"asset_id": "wanted"}).json()
        assert [row["id"] for row in caps["requests"]] == ["caption-new", "caption-old"]
        assert caps["next_before"] is None
        assert client.get("/api/ai/history/captions", params={"asset_id": "unseen"}).json() == {
            "requests": [], "next_before": None
        }

    with sqlite3.connect(tmp_path / "ai-review.sqlite") as db:
        names = {row[1] for row in db.execute("PRAGMA index_list(requests)")}
        assert {"ai_box_history", "ai_caption_history"} <= names
        assert db.execute("SELECT count(*) FROM requests").fetchone()[0] == 257
