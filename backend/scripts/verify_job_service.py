"""离线验证 JobService 的编辑、重生成、合成与续作。"""

import sys
import tempfile
import wave
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import jobs.service as service_module  # noqa: E402
from config import Configuration  # noqa: E402
from jobs import (  # noqa: E402
    JobStage,
    JobStatus,
    JobStore,
    ScriptTurnState,
    TurnStatus,
)
from jobs.service import (  # noqa: E402
    JobBusyError,
    JobService,
    TurnContentInvalidError,
    TurnIndexInvalidError,
)


def write_silent_wav(path: Path, duration_ms: int = 500) -> None:
    """写一个静音 wav。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        frames = int(16000 * duration_ms / 1000)
        handle.writeframes(b"\x00\x00" * frames)


def read_wav_ms(path: str | Path) -> int | None:
    """读取 wav 时长。"""
    with wave.open(str(path), "rb") as handle:
        return int(handle.getnframes() / handle.getframerate() * 1000)


class FakeAudioService:
    """不调用真实 TTS 的假服务。"""

    def __init__(self, config: Configuration) -> None:
        self.config = config

    def generate_turn_audio(
        self,
        script: list[dict[str, str]],
        index: int,
        output_dir: str | Path,
        *,
        cancel_event=None,
    ) -> str:
        role = script[index]["role"]
        path = Path(output_dir) / f"{index:03d}_{role}.wav"
        write_silent_wav(path, 400 + index * 100)
        return str(path)

    @staticmethod
    def read_duration_ms(path: str | Path) -> int | None:
        return read_wav_ms(path)


class FakeSynthService:
    """不调用 FFmpeg 的假合成器。"""

    def __init__(self, config: Configuration) -> None:
        self.config = config

    def synthesize_podcast(
        self,
        audio_files: list[str],
        task_id: str = "default",
        cancel_check=None,
        output_path=None,
    ) -> str:
        assert audio_files
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"fake-mp3")
        return str(target)


class DummyAgent:
    """用于占用 registry 的假 agent。"""

    def __init__(self) -> None:
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


def main() -> int:
    """运行验证用例。"""
    original_audio = service_module.AudioGenerationService
    original_synth = service_module.PodcastSynthesisService
    service_module.AudioGenerationService = FakeAudioService
    service_module.PodcastSynthesisService = FakeSynthService
    try:
        with tempfile.TemporaryDirectory(prefix="voxrec_job_service_") as tmp:
            store = JobStore(Path(tmp))
            service = JobService(store=store)
            config = Configuration.from_env()
            job = service.create_job("测试主题", config)
            store.update(job.job_id, status=JobStatus.SCRIPT_READY, stage=JobStage.SCRIPT)

            turns = [
                ScriptTurnState(index=0, role="Host", content="第一句", status=TurnStatus.READY),
                ScriptTurnState(index=1, role="Guest", content="第二句", status=TurnStatus.READY),
            ]
            audio_dir = store.audio_dir(job.job_id)
            for turn in turns:
                path = audio_dir / f"{turn.index:03d}_{turn.role}.wav"
                write_silent_wav(path)
                turn.audio_file = f"audio/{path.name}"
                turn.duration_ms = read_wav_ms(path)
            store.save_script(job.job_id, turns)

            edited = service.edit_turn(job.job_id, 0, {"content": "改过的第一句"})
            assert edited["turn"]["content"] == "改过的第一句"
            assert edited["podcast_stale"] is True

            for bad_index in (-1, 99):
                try:
                    service.edit_turn(job.job_id, bad_index, {"content": "x"})
                except TurnIndexInvalidError:
                    pass
                else:
                    raise AssertionError("invalid index accepted")

            try:
                service.edit_turn(job.job_id, 0, {"content": "   "})
            except TurnContentInvalidError:
                pass
            else:
                raise AssertionError("empty content accepted")

            regenerated = service.regenerate_turn(job.job_id, 1)
            assert regenerated["turn"]["tts_revision"] == 1
            assert store.podcast_path(job.job_id).exists()
            assert store.load(job.job_id).status == JobStatus.DONE

            store.podcast_path(job.job_id).unlink()
            resynth = service.resynthesize(job.job_id)
            assert resynth["podcast_stale"] is False
            assert store.podcast_path(job.job_id).exists()

            events = list(service.resume_stream(job.job_id, "synthesis"))
            types = [event.get("type") for event in events]
            assert types[0] == "job_started"
            assert "podcast_ready" in types and types[-1] == "done"

            turns = store.load_script(job.job_id)
            missing_path = store.resolve_artifact(job.job_id, turns[0].audio_file)
            missing_path.unlink()
            turns[0].audio_file = None
            turns[0].status = TurnStatus.PENDING
            store.save_script(job.job_id, turns)

            events = list(service.resume_stream(job.job_id, "audio"))
            types = [event.get("type") for event in events]
            assert types[0] == "job_started"
            assert types.count("audio_progress") == len(turns)
            assert "podcast_ready" in types and types[-1] == "done"
            assert store.load_script(job.job_id)[0].audio_file

            dummy = DummyAgent()
            service.registry.register(job.job_id, dummy)
            try:
                service.edit_turn(job.job_id, 0, {"content": "运行中"})
            except JobBusyError:
                pass
            else:
                raise AssertionError("edit accepted while job is running")
            finally:
                service.registry.unregister(job.job_id)

            try:
                service.edit_turn(job.job_id, 0, {"unknown": "x"})
            except TurnContentInvalidError:
                pass
            else:
                raise AssertionError("unknown field accepted")

            missing_id = "20200101_000000_dead"
            try:
                service.get_job(missing_id)
            except Exception:
                pass
            else:
                raise AssertionError("missing job accepted")

            assert service.list_jobs(limit=5)

    finally:
        service_module.AudioGenerationService = original_audio
        service_module.PodcastSynthesisService = original_synth

    print("PASS: job service")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
