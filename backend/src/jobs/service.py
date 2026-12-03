"""Job 应用服务：编辑、重生成、重新合成与续作。"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from config import Configuration
from jobs.models import (
    EDITABLE_STATUSES,
    JobRecord,
    JobStage,
    JobStatus,
    ScriptTurnState,
    TurnStatus,
    now_iso,
)
from jobs.registry import JobRegistry
from jobs.store import JobStore, JobStoreError
from services.audio_generator import AudioGenerationService
from services.audio_synthesizer import PodcastSynthesisService

logger = logging.getLogger(__name__)

MAX_TURN_CHARS = 1000


class JobServiceError(Exception):
    """Job 应用层异常。"""

    code = "JOB_ERROR"
    http_status = 400


class JobNotFoundError(JobServiceError):
    """job 不存在。"""

    code = "JOB_NOT_FOUND"
    http_status = 404


class JobBusyError(JobServiceError):
    """job 正在运行或另一个操作持有锁。"""

    code = "JOB_BUSY"
    http_status = 409


class JobStateInvalidError(JobServiceError):
    """当前状态不允许该操作。"""

    code = "JOB_STATE_INVALID"
    http_status = 409


class TurnIndexInvalidError(JobServiceError):
    """句子下标越界。"""

    code = "TURN_INDEX_OUT_OF_RANGE"
    http_status = 400


class TurnContentInvalidError(JobServiceError):
    """台词内容为空或超长。"""

    code = "TURN_CONTENT_EMPTY"
    http_status = 400


class TTSFailedError(JobServiceError):
    """单句 TTS 失败。"""

    code = "TTS_FAILED"
    http_status = 502


class SynthesisFailedError(JobServiceError):
    """合成失败。"""

    code = "SYNTHESIS_FAILED"
    http_status = 502


class ResumeUnavailableError(JobServiceError):
    """缺少续作所需产物。"""

    code = "RESUME_UNAVAILABLE"
    http_status = 409


class JobService:
    """协调 JobStore、JobRegistry 与音频服务。"""

    def __init__(
        self,
        store: JobStore | None = None,
        registry: JobRegistry | None = None,
    ) -> None:
        """初始化服务。"""
        self.store = store or JobStore()
        self.registry = registry or JobRegistry()
        self.store.recover()

    # ------------------------------------------------------------------
    # 创建与查询
    # ------------------------------------------------------------------
    @staticmethod
    def config_snapshot(config: Configuration) -> dict[str, Any]:
        """提取可公开的配置快照，不包含密钥。"""
        return {
            "search_depth": config.search_depth,
            "production_mode": config.production_mode,
            "model": config.active_llm_model(),
            "reasoning_effort": config.llm_reasoning_effort,
            "search_api": config.search_api.value,
            "podcast_style": config.podcast_style,
            "podcast_script_target_turns": config.podcast_script_target_turns,
            "enable_intro_bgm": config.enable_intro_bgm,
        }

    def create_job(self, topic: str, config: Configuration, *, source: str = "stream") -> JobRecord:
        """创建 job 记录。"""
        return self.store.create(topic, self.config_snapshot(config), source=source)

    def build_agent(self, config: Configuration, job: JobRecord) -> Any:
        """为 job 创建带持久化的 agent。"""
        from agent import DeepResearchAgent

        return DeepResearchAgent(config=config, job_store=self.store, job_id=job.job_id)

    def get_job(self, job_id: str) -> JobRecord:
        """读取 job，统一转换为业务异常。"""
        try:
            return self.store.load(job_id)
        except JobStoreError as exc:
            raise JobNotFoundError(str(exc)) from exc

    def list_jobs(self, limit: int = 10) -> list[JobRecord]:
        """列出可读 job。"""
        return self.store.list_jobs(limit=limit)

    def get_script(self, job_id: str) -> list[ScriptTurnState]:
        """读取脚本。"""
        try:
            return self.store.load_script(job_id)
        except JobStoreError as exc:
            raise JobStateInvalidError(str(exc)) from exc

    def get_report(self, job_id: str) -> str:
        """读取 job 的报告正文。"""
        self.get_job(job_id)
        try:
            return self.store.load_text(job_id, "report.md")
        except JobStoreError as exc:
            raise JobStateInvalidError(str(exc)) from exc

    # ------------------------------------------------------------------
    # 编辑
    # ------------------------------------------------------------------
    def edit_turn(self, job_id: str, index: int, patch: dict[str, Any]) -> dict[str, Any]:
        """修改单句文本、情绪或音频标签。"""
        job = self.get_job(job_id)
        self._ensure_editable(job)
        lock = self.registry.operation_lock(job_id)
        if not lock.acquire(blocking=False):
            raise JobBusyError("another operation is running for this job")
        try:
            turns = self._require_script(job_id)
            turn = self._require_turn(turns, index)

            allowed = {"content", "emotion", "audio_tag"}
            unknown = set(patch) - allowed
            if unknown:
                raise TurnContentInvalidError(f"unsupported fields: {', '.join(sorted(unknown))}")
            if not patch:
                raise TurnContentInvalidError("no editable fields provided")

            if "content" in patch:
                raw_content = patch["content"]
                if raw_content is None:
                    raise TurnContentInvalidError("content must not be null")
                content = str(raw_content).strip()
                if not content:
                    raise TurnContentInvalidError("content must not be empty")
                if len(content) > MAX_TURN_CHARS:
                    raise TurnContentInvalidError(f"content exceeds {MAX_TURN_CHARS} characters")
                turn.content = content
            if "emotion" in patch:
                value = patch["emotion"]
                turn.emotion = str(value).strip() if value is not None and str(value).strip() else None
            if "audio_tag" in patch:
                value = patch["audio_tag"]
                turn.audio_tag = str(value).strip() if value is not None and str(value).strip() else None

            turn.edited = True
            turn.updated_at = now_iso()
            self.store.save_script(job_id, turns)
            job.podcast_stale = True
            self.store.save_job(job)
            return {"turn": turn.to_dict(), "podcast_stale": True}
        finally:
            lock.release()

    # ------------------------------------------------------------------
    # 音频重生成与合成
    # ------------------------------------------------------------------
    def regenerate_turn(self, job_id: str, index: int) -> dict[str, Any]:
        """重生成单句音频并重新合成整期。"""
        job = self.get_job(job_id)
        self._ensure_editable(job)
        turns = self._require_script(job_id)
        turn = self._require_turn(turns, index)
        if not turn.content:
            raise TurnContentInvalidError("turn content is empty")

        lock = self.registry.operation_lock(job_id)
        if not lock.acquire(blocking=False):
            raise JobBusyError("another operation is running for this job")
        try:
            config = self.config_for_job(job)
            audio = AudioGenerationService(config)
            tts_started = time.monotonic()
            try:
                generated = audio.generate_turn_audio(
                    self._turn_dicts(turns),
                    index,
                    self.store.audio_dir(job_id),
                )
            except Exception as exc:
                raise TTSFailedError(str(exc)) from exc
            tts_ms = round((time.monotonic() - tts_started) * 1000)
            if not generated:
                raise TTSFailedError("TTS returned no audio")

            turn.audio_file = f"audio/{Path(generated).name}"
            turn.duration_ms = AudioGenerationService.read_duration_ms(generated)
            turn.status = TurnStatus.READY
            turn.tts_revision += 1
            turn.updated_at = now_iso()
            self.store.save_script(job_id, turns)

            synthesis_started = time.monotonic()
            podcast = self._synthesize(job, turns, config)
            synthesis_ms = round((time.monotonic() - synthesis_started) * 1000)

            job.status = JobStatus.DONE
            job.stage = JobStage.DONE
            job.error = None
            job.podcast_stale = False
            job.timings["regenerate_tts"] = tts_ms
            job.timings["regenerate_synthesis"] = synthesis_ms
            job.artifacts["podcast"] = "podcast.mp3"
            self.store.save_job(job)
            return {
                "turn": turn.to_dict(),
                "tts_ms": tts_ms,
                "synthesis_ms": synthesis_ms,
                "podcast": self._podcast_payload(job, podcast),
                "podcast_stale": False,
            }
        finally:
            lock.release()

    def resynthesize(self, job_id: str) -> dict[str, Any]:
        """只用现有 wav 重新合成整期。"""
        job = self.get_job(job_id)
        if self.registry.is_running(job_id):
            raise JobBusyError("job is still running")
        turns = self._require_script(job_id)
        lock = self.registry.operation_lock(job_id)
        if not lock.acquire(blocking=False):
            raise JobBusyError("another operation is running for this job")
        try:
            config = self.config_for_job(job)
            started = time.monotonic()
            podcast = self._synthesize(job, turns, config)
            elapsed = round((time.monotonic() - started) * 1000)
            job.podcast_stale = False
            job.error = None
            job.timings["resynthesis"] = elapsed
            job.artifacts["podcast"] = "podcast.mp3"
            self.store.save_job(job)
            return {
                "synthesis_ms": elapsed,
                "podcast": self._podcast_payload(job, podcast),
                "podcast_stale": False,
            }
        finally:
            lock.release()

    # ------------------------------------------------------------------
    # 续作
    # ------------------------------------------------------------------
    def resume_stream(
        self,
        job_id: str,
        from_stage: str,
        cancel_check: Callable[[], bool] | None = None,
    ) -> Iterator[dict[str, Any]]:
        """从音频或合成阶段续作，返回与首次生成一致的事件流。"""
        if from_stage not in {"audio", "synthesis"}:
            raise JobStateInvalidError("from must be 'audio' or 'synthesis'")
        job = self.get_job(job_id)
        if self.registry.is_running(job_id):
            raise JobBusyError("job is still running")
        turns = self._require_script(job_id)
        if not turns:
            raise ResumeUnavailableError("script is missing")

        lock = self.registry.operation_lock(job_id)

        def generator() -> Iterator[dict[str, Any]]:
            if not lock.acquire(blocking=False):
                yield {
                    "type": "error",
                    "detail": "另一项操作正在进行，请稍后重试",
                    "job_id": job_id,
                }
                return
            try:
                yield {
                    "type": "job_started",
                    "job_id": job_id,
                    "topic": job.topic,
                    "resumed": True,
                    "from": from_stage,
                }
                config = self.config_for_job(job)
                if from_stage == "audio":
                    job.status = JobStatus.AUDIO_GENERATING
                    job.stage = JobStage.AUDIO
                    self.store.save_job(job)
                    yield from self._resume_audio(job, turns, config, cancel_check)
                else:
                    yield {
                        "type": "stage_change",
                        "stage": "synthesis",
                        "message": "正在用现有音频重新合成整期...",
                    }

                if cancel_check and cancel_check():
                    yield {"type": "cancelled", "message": "续作已取消", "job_id": job_id}
                    return

                podcast = self._synthesize(job, turns, config)
                job.status = JobStatus.DONE
                job.stage = JobStage.DONE
                job.podcast_stale = False
                job.error = None
                job.artifacts["podcast"] = "podcast.mp3"
                self.store.save_job(job)
                yield {
                    "type": "podcast_ready",
                    "file": podcast,
                    "url": self._podcast_url(job_id),
                    "job_id": job_id,
                }
                yield {"type": "done", "job_id": job_id}
            except JobServiceError as exc:
                job.status = JobStatus.FAILED
                job.error = {"stage": job.stage.value, "code": exc.code, "message": str(exc)}
                self.store.save_job(job)
                yield {"type": "error", "detail": str(exc), "job_id": job_id}
            except Exception as exc:
                logger.exception("Resume failed for job %s", job_id)
                job.status = JobStatus.FAILED
                job.error = {"stage": job.stage.value, "code": "RESUME_FAILED", "message": str(exc)}
                self.store.save_job(job)
                yield {"type": "error", "detail": "续作失败，请稍后重试", "job_id": job_id}
            finally:
                lock.release()

        return generator()

    def _resume_audio(
        self,
        job: JobRecord,
        turns: list[ScriptTurnState],
        config: Configuration,
        cancel_check: Callable[[], bool] | None = None,
    ) -> Iterator[dict[str, Any]]:
        """补齐缺失音频并逐个产出进度事件。"""
        audio = AudioGenerationService(config)
        total = len(turns)
        generated_files: list[str] = []
        yield {
            "type": "stage_change",
            "stage": "audio",
            "message": f"正在补齐 {total} 句语音...",
        }
        yield {"type": "audio_start", "total": total, "job_id": job.job_id}

        for turn in turns:
            if cancel_check and cancel_check():
                yield {"type": "cancelled", "message": "续作已取消", "job_id": job.job_id}
                return
            existing = None
            if turn.audio_file:
                candidate = self.store.resolve_artifact(job.job_id, turn.audio_file)
                if candidate.exists():
                    existing = candidate
            if existing is None:
                try:
                    path = audio.generate_turn_audio(
                        self._turn_dicts(turns),
                        turn.index,
                        self.store.audio_dir(job.job_id),
                    )
                except Exception as exc:
                    raise TTSFailedError(f"turn {turn.index} TTS failed: {exc}") from exc
                if not path:
                    raise TTSFailedError(f"turn {turn.index} TTS returned no audio")
                turn.audio_file = f"audio/{Path(path).name}"
                turn.duration_ms = AudioGenerationService.read_duration_ms(path)
                turn.status = TurnStatus.READY
                turn.updated_at = now_iso()
                self.store.save_script(job.job_id, turns)
            generated_files.append(str(self.store.resolve_artifact(job.job_id, turn.audio_file)))
            yield {
                "type": "audio_progress",
                "job_id": job.job_id,
                "current": turn.index + 1,
                "total": total,
                "role": turn.role,
                "preview": turn.content[:30],
                "message": f"[TTS {turn.index + 1}/{total}] {turn.role} 语音已就绪",
            }

        yield {
            "type": "audio_generated",
            "job_id": job.job_id,
            "files": generated_files,
            "count": len(generated_files),
        }

    # ------------------------------------------------------------------
    # 辅助
    # ------------------------------------------------------------------
    def config_for_job(self, job: JobRecord) -> Configuration:
        """根据 job 快照重建运行配置（仅用于音频/合成）。"""
        snapshot = job.config_snapshot
        search_depth = str(snapshot.get("search_depth") or "deep")
        if search_depth not in {"quick", "deep"}:
            search_depth = "deep"
        style = str(snapshot.get("podcast_style") or "plain")
        if style not in {"plain", "professional", "news"}:
            style = "plain"
        overrides = Configuration.apply_production_preset(
            search_depth=search_depth,
            podcast_duration="standard",
            podcast_style=style,
        )
        overrides["require_report_outline_confirmation"] = False
        overrides["enable_intro_bgm"] = bool(snapshot.get("enable_intro_bgm", True))
        return Configuration.from_env(overrides)

    def _ensure_editable(self, job: JobRecord) -> None:
        if self.registry.is_running(job.job_id) or job.status in JobStatus.running():
            raise JobBusyError("job is still running")
        if job.status not in EDITABLE_STATUSES:
            raise JobStateInvalidError(f"job status does not allow editing: {job.status.value}")

    def _require_script(self, job_id: str) -> list[ScriptTurnState]:
        turns = self.get_script(job_id)
        if not turns:
            raise JobStateInvalidError("script is not ready")
        return turns

    @staticmethod
    def _require_turn(turns: list[ScriptTurnState], index: int) -> ScriptTurnState:
        if not isinstance(index, int) or not 0 <= index < len(turns):
            raise TurnIndexInvalidError(f"turn index out of range: {index}")
        return turns[index]

    @staticmethod
    def _turn_dicts(turns: list[ScriptTurnState]) -> list[dict[str, str]]:
        return [
            {
                "role": turn.role,
                "content": turn.content,
                "emotion": turn.emotion or "",
                "audio_tag": turn.audio_tag or "",
            }
            for turn in turns
        ]

    def _synthesize(
        self,
        job: JobRecord,
        turns: list[ScriptTurnState],
        config: Configuration,
    ) -> str:
        """按脚本顺序收集 wav 并合成整期。"""
        audio_paths: list[str] = []
        missing: list[int] = []
        for turn in turns:
            if not turn.audio_file:
                missing.append(turn.index)
                continue
            path = self.store.resolve_artifact(job.job_id, turn.audio_file)
            if not path.exists():
                missing.append(turn.index)
                continue
            audio_paths.append(str(path))
        if missing:
            raise SynthesisFailedError(f"missing audio for turns: {missing}")

        synthesizer = PodcastSynthesisService(config)
        try:
            podcast = synthesizer.synthesize_podcast(
                audio_paths,
                task_id=job.job_id,
                output_path=self.store.podcast_path(job.job_id),
            )
        except Exception as exc:
            raise SynthesisFailedError(str(exc)) from exc
        if not podcast:
            raise SynthesisFailedError("synthesizer returned no output")
        return podcast

    def _podcast_url(self, job_id: str) -> str:
        return f"/output/jobs/{job_id}/podcast.mp3"

    def _podcast_payload(self, job: JobRecord, path: str) -> dict[str, Any]:
        return {
            "file": Path(path).name,
            "url": self._podcast_url(job.job_id),
            "refreshed_at": job.updated_at,
        }
