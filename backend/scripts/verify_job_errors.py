"""离线验证 JobService 的错误码与 HTTP 状态映射。"""

# ruff: noqa: E402

from __future__ import annotations

import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import jobs.service as service_module
from config import Configuration
from jobs import JobStage, JobStatus, JobStore, ScriptTurnState, TurnStatus
from jobs.service import (
    JobBusyError,
    JobNotFoundError,
    JobService,
    JobServiceError,
    JobStateInvalidError,
    SynthesisFailedError,
    TTSFailedError,
    TurnContentInvalidError,
    TurnIndexInvalidError,
)

MISSING_JOB = "20200101_000000_dead"


class DummyAgent:
    """占用 registry 的假 agent。"""

    def cancel(self) -> None:
        pass


class FailingAudioService:
    """模拟 TTS 失败。"""

    def __init__(self, config: Configuration) -> None:
        self.config = config

    def generate_turn_audio(self, *args: Any, **kwargs: Any) -> str:
        raise RuntimeError("tts unavailable")


def _expect(error_cls: type[JobServiceError], action: Callable[[], Any]) -> JobServiceError:
    try:
        action()
    except error_cls as exc:
        assert exc.code == error_cls.code, (exc.code, error_cls.code)
        assert exc.http_status == error_cls.http_status, (exc.http_status, error_cls.http_status)
        return exc
    except Exception as exc:  # noqa: BLE001 - 错误类型不符时给出可读信息
        raise AssertionError(f"expected {error_cls.__name__}, got {type(exc).__name__}: {exc}") from exc
    raise AssertionError(f"expected {error_cls.__name__}, nothing raised")


def _ready_job(service: JobService, store: JobStore, topic: str) -> str:
    job = service.create_job(topic, Configuration.from_env())
    store.update(job.job_id, status=JobStatus.SCRIPT_READY, stage=JobStage.SCRIPT)
    store.save_script(
        job.job_id,
        [
            ScriptTurnState(
                index=0,
                role="Host",
                content="第一句",
                status=TurnStatus.READY,
                audio_file=None,
            )
        ],
    )
    return job.job_id


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="voxrec_job_errors_") as tmp:
        store = JobStore(Path(tmp))
        service = JobService(store=store)

        _expect(JobNotFoundError, lambda: service.get_job(MISSING_JOB))
        _expect(JobNotFoundError, lambda: service.edit_turn(MISSING_JOB, 0, {"content": "x"}))
        _expect(JobNotFoundError, lambda: list(service.resume_stream(MISSING_JOB, "audio")))

        running = service.create_job("运行中任务", Configuration.from_env())
        _expect(JobBusyError, lambda: service.edit_turn(running.job_id, 0, {"content": "x"}))
        _expect(JobStateInvalidError, lambda: list(service.resume_stream(running.job_id, "video")))

        no_script = service.create_job("缺脚本任务", Configuration.from_env())
        store.update(no_script.job_id, status=JobStatus.SCRIPT_READY, stage=JobStage.SCRIPT)
        _expect(JobStateInvalidError, lambda: service.edit_turn(no_script.job_id, 0, {"content": "x"}))
        # 当前实现里缺脚本统一报 JOB_STATE_INVALID，RESUME_UNAVAILABLE 尚未触发。
        _expect(JobStateInvalidError, lambda: list(service.resume_stream(no_script.job_id, "audio")))

        job_id = _ready_job(service, store, "错误码任务")
        for bad_index in (-1, 1, 99):
            _expect(TurnIndexInvalidError, lambda i=bad_index: service.edit_turn(job_id, i, {"content": "x"}))

        for patch in ({"content": ""}, {"content": "   "}, {"content": None}, {"unknown": "x"}, {}):
            _expect(TurnContentInvalidError, lambda p=patch: service.edit_turn(job_id, 0, dict(p)))
        _expect(
            TurnContentInvalidError,
            lambda: service.edit_turn(job_id, 0, {"content": "长" * 1001}),
        )

        original_audio = service_module.AudioGenerationService
        service_module.AudioGenerationService = FailingAudioService
        try:
            _expect(TTSFailedError, lambda: service.regenerate_turn(job_id, 0))
        finally:
            service_module.AudioGenerationService = original_audio

        _expect(SynthesisFailedError, lambda: service.resynthesize(job_id))

        dummy = DummyAgent()
        service.registry.register(job_id, dummy)
        try:
            _expect(JobBusyError, lambda: service.resynthesize(job_id))
        finally:
            service.registry.unregister(job_id)

    print("PASS: job error codes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
