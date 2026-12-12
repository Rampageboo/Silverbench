import threading
from concurrent.futures import ThreadPoolExecutor

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend_api import lifecycle
from backend_api.main import app

PREPARE = "/api/lifecycle/prepare-stop"
CANCEL = "/api/lifecycle/cancel-stop"


def _client(blockers):
    api = FastAPI()

    @api.post("/api/example")
    def save():
        return {"saved": True}

    install = lifecycle.install_lifecycle_guard
    install(api, blockers)
    return TestClient(api)


def test_desktop_stop_lists_activities_and_does_not_lock_on_failure(monkeypatch):
    from backend_api import gallery, main, training_runner
    from backend.mocap import takes

    monkeypatch.setattr(main.service, "shutdown_blockers", lambda: ["A dataset export is still running."])
    monkeypatch.setattr(training_runner, "get_status", lambda: {"running": True})
    monkeypatch.setattr(takes, "has_shutdown_work", lambda: True)
    monkeypatch.setattr(gallery, "has_active_jobs", lambda: True)

    with TestClient(app) as client:
        stopped = client.post(PREPARE).json()
        assert stopped == {
            "ok": False,
            "blockers": [
                "A dataset export is still running.",
                "YOLO training or model export is still running.",
                "Motion capture or a motion edit is still being written.",
                "The gallery has running or queued work.",
            ],
        }
        assert client.post(PREPARE).json() == stopped


def test_pending_request_blocks_stop_and_can_finish():
    entered = threading.Event()
    finish = threading.Event()
    api = FastAPI()

    @api.post("/api/example")
    def write():
        entered.set()
        assert finish.wait(timeout=5)
        return {"saved": True}

    lifecycle.install_lifecycle_guard(api, lambda: [])
    with TestClient(api) as client, ThreadPoolExecutor(max_workers=1) as executor:
        ongoing = executor.submit(client.post, "/api/example")
        try:
            assert entered.wait(timeout=5)
            response = client.post(PREPARE).json()
            assert not response["ok"]
            assert "still saving or running" in response["blockers"][0]
        finally:
            finish.set()
        assert ongoing.result(timeout=5).json() == {"saved": True}
        assert client.post(PREPARE).json()["ok"]


def test_prepare_holds_new_writes_until_own_ticket_releases_them():
    with _client(lambda: []) as client:
        token = client.post(PREPARE).json()["token"]
        assert client.post(PREPARE).json()["ok"] is False
        assert client.post("/api/example").status_code == 409
        assert client.post(CANCEL, json={"token": "other"}).status_code == 200
        assert client.post("/api/example").status_code == 409
        assert client.post(CANCEL, json={"token": token}).status_code == 200
        assert client.post("/api/example").json() == {"saved": True}


def test_write_lease_expires_if_native_window_disappears(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(lifecycle, "monotonic", lambda: clock[0])
    with _client(lambda: []) as client:
        assert client.post(PREPARE).json()["ok"]
        clock[0] += lifecycle._LEASE_SECONDS + 1
        assert client.post("/api/example").json() == {"saved": True}



def test_gallery_worker_counts_as_active_after_database_job_completes(tmp_path, monkeypatch):
    from backend.gallery_library import GalleryLibrary

    still_working = threading.Event()
    finish = threading.Event()
    gallery = GalleryLibrary(tmp_path / "gallery", autostart=False)
    source = tmp_path / "images"
    source.mkdir()
    gallery.add_root(str(source), "local", True)
    monkeypatch.setattr(
        gallery, "get_settings",
        lambda: {"autoReverse": True},
    )

    def reverse(*, quiet):
        assert quiet
        still_working.set()
        assert finish.wait(timeout=5)
        return {}

    monkeypatch.setattr(gallery, "queue_reverse", reverse)
    job = gallery.scan()
    gallery.start()
    try:
        assert still_working.wait(timeout=5)
        # The scan has committed "completed" while its follow-up is still running.
        assert next(item["status"] for item in gallery.jobs() if item["id"] == job["id"]) == "completed"
        assert gallery.has_active_jobs()
    finally:
        finish.set()
        gallery.close()
