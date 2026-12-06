"""Pacing and GPU core-temperature checks for local tagging jobs."""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from time import monotonic, sleep

TEMPERATURE_POLL_SECONDS = 2


class TaggingThermalPause(RuntimeError):
    """Stop and release the GPU worker before the user can resume the job."""


@dataclass(frozen=True)
class TaggingLoadSettings:
    enabled: bool = False
    batch_size: int = 8
    cooldown_seconds: int = 20
    max_gpu_temp_c: int = 78


def get_tagging_load_settings(settings: dict) -> TaggingLoadSettings:
    value = settings.get("taggingLowLoad", {})
    if not isinstance(value, dict) or type(value.get("enabled", False)) is not bool:
        raise ValueError("低负载打标设置需要有效的启用选项。")

    def integer(key: str, default: int, minimum: int, maximum: int, label: str) -> int:
        number = value.get(key, default)
        if type(number) is not int or not minimum <= number <= maximum:
            raise ValueError(f"{label}必须是 {minimum}–{maximum} 之间的整数。")
        return number

    return TaggingLoadSettings(
        enabled=value.get("enabled", False),
        batch_size=integer("batchSize", 8, 1, 200, "每批图片数"),
        cooldown_seconds=integer("cooldownSeconds", 20, 1, 600, "批间冷却秒数"),
        max_gpu_temp_c=integer("maxGpuTempC", 78, 40, 95, "GPU 暂停温度"),
    )


def hottest_nvidia_gpu_c() -> float:
    # Read all NVIDIA GPUs. NVIDIA-SMI indexes are not guaranteed to match CUDA
    # ordinals, and guessing could leave the working card unmonitored.
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader,nounits"],
            check=True,
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        temperatures = [float(line) for line in result.stdout.splitlines() if line.strip()]
        if not temperatures or any(not 0 < temp <= 125 for temp in temperatures):
            raise ValueError("Invalid GPU temperature")
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        raise TaggingThermalPause("无法读取 NVIDIA GPU 温度。确认 nvidia-smi 能正常读数后再继续。") from error
    return max(temperatures)


class TaggingThrottle:
    def __init__(self, settings: TaggingLoadSettings, progress: dict):
        self.settings = settings
        self.progress = progress
        self._next_sample = 0.0
        self._batch_count = 0
        for key in ("taggingPauseReason", "gpuTemperatureC", "gpuTemperatureLimitC", "coolingDown"):
            progress.pop(key, None)
        if settings.enabled:
            progress["gpuTemperatureLimitC"] = settings.max_gpu_temp_c

    def check_temperature(self) -> None:
        now = monotonic()
        if not self.settings.enabled or now < self._next_sample:
            return
        self._next_sample = now + TEMPERATURE_POLL_SECONDS
        try:
            temperature = hottest_nvidia_gpu_c()
        except TaggingThermalPause:
            self.progress.pop("gpuTemperatureC", None)
            raise
        self.progress["gpuTemperatureC"] = temperature
        if temperature >= self.settings.max_gpu_temp_c:
            raise TaggingThermalPause(
                f"NVIDIA GPU 核心温度 {temperature:g} °C，已达到 {self.settings.max_gpu_temp_c} °C 暂停阈值。"
                "冷却后点击 Resume。"
            )

    def before_item(self, running, publish) -> bool:
        if not self.settings.enabled or self._batch_count < self.settings.batch_size:
            return running()
        self._batch_count = 0
        self.progress["coolingDown"] = True
        self.progress["currentPath"] = ""
        publish()
        deadline = monotonic() + self.settings.cooldown_seconds
        try:
            while running():
                remaining = deadline - monotonic()
                if remaining <= 0:
                    return True
                sleep(min(remaining, 0.25))
            return False
        finally:
            self.progress.pop("coolingDown", None)
            publish()

    def finish_item(self) -> None:
        if self.settings.enabled:
            self._batch_count += 1
