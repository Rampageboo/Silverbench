import subprocess

import pytest
from PIL import Image

from backend import gallery_dataset_tagging, gallery_inference, gallery_tagging_thermal as thermal
from backend.gallery_inference import PIXAI_V10_MODEL_ID, WD_MODEL_ID
from backend.gallery_library import GalleryLibrary


def test_temperature_uses_all_nvidia_gpus_and_rejects_missing_readings(monkeypatch):
    output = "61.25\n79.5\n"

    def execute(args, **kwargs):
        assert args[1] == "--query-gpu=temperature.gpu"
        return subprocess.CompletedProcess(args, 0, output)

    monkeypatch.setattr(thermal.subprocess, "run", execute)
    assert thermal.hottest_nvidia_gpu_c() == 79.5
    output = "61\nN/A\n"
    with pytest.raises(thermal.TaggingThermalPause, match="无法读取"):
        thermal.hottest_nvidia_gpu_c()


def test_low_load_cools_between_batches(monkeypatch):
    clock = 0.0
    states = []
    progress = {}

    def sleep(seconds):
        nonlocal clock
        clock += seconds

    monkeypatch.setattr(thermal, "monotonic", lambda: clock)
    monkeypatch.setattr(thermal, "sleep", sleep)
    monkeypatch.setattr(thermal, "hottest_nvidia_gpu_c", lambda: 61)
    throttle = thermal.TaggingThrottle(thermal.TaggingLoadSettings(True, 2, 20, 78), progress)

    def running():
        throttle.check_temperature()
        return True

    def publish():
        states.append(progress.get("coolingDown", False))

    for _ in range(2):
        assert throttle.before_item(running, publish)
        throttle.finish_item()
    assert clock == 0
    assert throttle.before_item(running, publish)
    assert clock == 20
    assert states == [True, False]


def _setup(library, tmp_path, monkeypatch):
    adapters = {name: {"ready": True} for name in ("wd_onnx", "dataset_wd", "pixai_v10")}
    monkeypatch.setattr(gallery_inference, "get_capabilities", lambda config: {"adapters": adapters})
    library.save_settings({"autoReverse": False, "taggingLowLoad": {"enabled": True}})
    images = tmp_path / "album"
    images.mkdir()
    for image, color in (("front.png", "red"), ("side.png", "blue")):
        Image.new("RGB", (8, 8), color).save(images / image)
    root = library.add_root(str(images))
    library.run_job(root["job"]["id"])
    return [item["id"] for item in library.list_assets()["items"]]


def _mark_running(library, job_id):
    with library.connection() as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (job_id,))


def _job(library, job_id):
    return next(job for job in library.jobs() if job["id"] == job_id)


def test_hot_tagger_is_closed_and_resume_only_processes_missing_labels(tmp_path, monkeypatch):
    directory = tmp_path / "library"
    temperature = 55
    calls = []
    closed = []
    stamp = {"modelSha256": "1" * 64, "tagsSha256": "2" * 64}
    monkeypatch.setattr(gallery_dataset_tagging, "model_fingerprints", lambda *args, **kwargs: {
        WD_MODEL_ID: stamp, PIXAI_V10_MODEL_ID: stamp
    })
    monkeypatch.setattr(thermal, "TEMPERATURE_POLL_SECONDS", 0)
    monkeypatch.setattr(thermal, "hottest_nvidia_gpu_c", lambda: temperature)

    class Worker:
        def __init__(self, adapter, config):
            self.adapter = adapter

        def reply(self, running):
            assert running()
            return {"ready": True}

        def predict(self, path, running):
            nonlocal temperature
            previous = self.adapter, path.name
            if self.adapter == "pixai_v10" and sum(k == self.adapter for k, _ in calls) == 1:
                temperature = 81
            calls.append(previous)
            assert running()
            return {"modelId": WD_MODEL_ID if self.adapter == "wd_onnx" else PIXAI_V10_MODEL_ID,
                    **stamp,
                    "runtimeVerified": True, "tags": [{"name": "tree", "category": "general", "probability": .8}]}

        def close(self):
            closed.append(self.adapter)

    monkeypatch.setattr(gallery_dataset_tagging, "DatasetTagger", Worker)
    library = GalleryLibrary(directory, autostart=False)
    ids = _setup(library, tmp_path, monkeypatch)
    # A stale empty array and an unverified result must both be recomputed.
    library._store_inference(ids[0], {"modelId": WD_MODEL_ID, "runtimeVerified": True, "tags": []})
    library._store_inference(ids[1], {"modelId": WD_MODEL_ID, "runtimeVerified": False,
                                     "tags": [{"name": "stale", "category": "general", "probability": .9}]})
    job_id = library.process(ids, "dataset")["id"]
    queued_id = library.process(ids, "pixai_v10")["id"]
    _mark_running(library, job_id)
    library._run_dataset_tag_job(job_id)

    paused = _job(library, job_id)
    assert paused["status"] == "paused"
    assert paused["progress"]["gpuTemperatureC"] == 81
    assert paused["progress"]["imported"] == 3
    assert "81 °C" in paused["progress"]["taggingPauseReason"]
    assert closed == ["wd_onnx", "pixai_v10"]
    assert _job(library, queued_id)["status"] == "paused"
    library.close()

    recovered = GalleryLibrary(directory, autostart=False)
    assert _job(recovered, job_id)["status"] == "paused"
    temperature = 54
    assert recovered.job_action(job_id, "resume")["status"] == "queued"
    _mark_running(recovered, job_id)
    recovered._run_dataset_tag_job(job_id)

    done = _job(recovered, job_id)
    assert done["status"] == "completed"
    assert done["progress"]["imported"] == 4
    assert sum(k == "wd_onnx" for k, _ in calls) == 2
    assert calls[-2] == calls[-1]  # Only the interrupted image was retried.
    assert all(set(recovered.asset(asset_id)["modelTags"]) == {WD_MODEL_ID, PIXAI_V10_MODEL_ID} for asset_id in ids)
    recovered.close()


def test_label_checksum_change_refreshes_only_the_affected_model(tmp_path, monkeypatch):
    library = GalleryLibrary(tmp_path / "library", autostart=False)
    ids = _setup(library, tmp_path, monkeypatch)[:1]
    wd = {"modelSha256": "a" * 64, "tagsSha256": "b" * 64}
    old_pixai = {"modelSha256": "c" * 64, "tagsSha256": "d" * 64}
    new_pixai = {**old_pixai, "tagsSha256": "e" * 64}
    monkeypatch.setattr(thermal, "hottest_nvidia_gpu_c", lambda: 55)
    monkeypatch.setattr(gallery_dataset_tagging, "model_fingerprints", lambda *args, **kwargs: {
        WD_MODEL_ID: wd, PIXAI_V10_MODEL_ID: new_pixai
    })

    def scores(model, stamp):
        return {"modelId": model, **stamp, "runtimeVerified": True,
                "tags": [{"name": "tree", "category": "general", "probability": .8}]}

    library._store_inference(ids[0], scores(WD_MODEL_ID, wd))
    library._store_inference(ids[0], scores(PIXAI_V10_MODEL_ID, old_pixai))
    calls = []

    class Worker:
        def __init__(self, adapter, config):
            calls.append(adapter)

        def reply(self, running):
            return {"ready": True}

        def predict(self, path, running):
            return scores(PIXAI_V10_MODEL_ID, new_pixai)

        def close(self):
            pass

    monkeypatch.setattr(gallery_dataset_tagging, "DatasetTagger", Worker)
    job_id = library.process(ids, "dataset")["id"]
    _mark_running(library, job_id)
    library._run_dataset_tag_job(job_id)
    assert _job(library, job_id)["status"] == "completed"
    assert calls == ["pixai_v10"]
    assert library.asset(ids[0])["modelTags"][WD_MODEL_ID] == scores(WD_MODEL_ID, wd)
    with library.connection() as db:
        row = db.execute("SELECT model_id,scores FROM model_tag_history WHERE asset_id=?", (ids[0],)).fetchone()
    assert row["model_id"] == PIXAI_V10_MODEL_ID and old_pixai["tagsSha256"] in row["scores"]
    library.close()


def test_lost_sensor_pauses_manual_wd_before_launch(tmp_path, monkeypatch):
    library = GalleryLibrary(tmp_path / "library", autostart=False)
    ids = _setup(library, tmp_path, monkeypatch)
    job_id = library.process(ids)["id"]
    _mark_running(library, job_id)

    def unreadable():
        raise thermal.TaggingThermalPause("GPU sensor unavailable")

    monkeypatch.setattr(thermal, "hottest_nvidia_gpu_c", unreadable)
    monkeypatch.setattr(gallery_inference, "start_wd_worker", lambda *args: pytest.fail("GPU worker started"))
    library._run_process_job(job_id)
    assert _job(library, job_id)["status"] == "paused"
    assert _job(library, job_id)["progress"]["nextIndex"] == 0
    library.close()


def test_interrupted_tagging_is_not_automatically_requeued_on_restart(tmp_path, monkeypatch):
    directory = tmp_path / "library"
    library = GalleryLibrary(directory, autostart=False)
    ids = _setup(library, tmp_path, monkeypatch)
    job_id = library.process(ids, "dataset")["id"]
    queued_id = library.process(ids, "pixai_v10")["id"]
    _mark_running(library, job_id)
    library.close()

    recovered = GalleryLibrary(directory, autostart=False)
    paused = _job(recovered, job_id)
    assert paused["status"] == "paused"
    assert "上次打标中断" in paused["progress"]["taggingPauseReason"]
    assert _job(recovered, queued_id)["status"] == "paused"
    recovered.close()
