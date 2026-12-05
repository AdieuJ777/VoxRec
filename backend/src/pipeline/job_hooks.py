"""Job 持久化钩子：把各阶段产物写回 ``output/jobs/{job_id}/``。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from jobs.models import JobStage, JobStatus, TurnStatus, build_turn_states, now_iso
from models import SummaryState
from services.audio_generator import AudioGenerationService

if TYPE_CHECKING:
    from jobs.store import JobStore
    from models import TodoItem

logger = logging.getLogger(__name__)


class JobHooksMixin:
    """为无 job 的调用保留空实现，便于同步/离线脚本复用。"""

    job_store: JobStore | None
    job_id: str | None

    # ------------------------------------------------------------------
    # Job 持久化钩子
    # ------------------------------------------------------------------
    def _has_job(self) -> bool:
        return self.job_store is not None and self.job_id is not None

    def _job_update(self, **fields: Any) -> None:
        """更新 job 元信息。"""
        if not self._has_job():
            return
        try:
            self.job_store.update(self.job_id, **fields)
        except Exception:
            logger.exception("Failed to update job metadata")

    def _save_plan(self, state: SummaryState) -> None:
        """保存任务规划。"""
        if not self._has_job():
            return
        self.job_store.save_json(
            self.job_id,
            "plan.json",
            {"tasks": [self._serialize_task(task) for task in state.todo_items]},
        )
        self._job_update(counts={**self._job_counts(state), "tasks": len(state.todo_items)})

    def _save_research(self, state: SummaryState) -> None:
        """保存研究阶段的摘要与来源。"""
        if not self._has_job():
            return
        tasks = [
            {
                "id": task.id,
                "title": task.title,
                "intent": task.intent,
                "query": task.query,
                "status": task.status,
                "summary": task.summary,
                "sources_summary": task.sources_summary,
                "notices": task.notices,
            }
            for task in state.todo_items
        ]
        self.job_store.save_json(self.job_id, "research.json", {"tasks": tasks})

    def _save_report(
        self,
        state: SummaryState,
        report: str,
        outline: dict[str, Any] | None,
    ) -> None:
        """保存报告与可选大纲。"""
        if not self._has_job():
            return
        self.job_store.save_text(self.job_id, "report.md", report)
        if outline:
            self.job_store.save_json(self.job_id, "outline.json", outline)
        self._job_update(
            artifacts={**self._job_artifacts(), "report": "report.md"},
            stage=JobStage.REPORT,
        )

    def _save_script(
        self,
        state: SummaryState,
        script: list[dict[str, Any]],
        blueprint: dict[str, Any] | None,
    ) -> None:
        """保存脚本与节目蓝图。"""
        if not self._has_job():
            return
        self.job_store.save_script(self.job_id, build_turn_states(script))
        if blueprint:
            self.job_store.save_json(self.job_id, "blueprint.json", blueprint)
        self._job_update(
            status=JobStatus.SCRIPT_READY,
            stage=JobStage.SCRIPT,
            artifacts={**self._job_artifacts(), "script": "script.json"},
            counts={**self._job_counts(state), "turns": len(script)},
        )

    def _save_audio_metadata(self, script: list[dict[str, Any]], audio_files: list[str]) -> None:
        """把已生成的 wav 路径与时长写回 script.json。"""
        if not self._has_job() or not audio_files:
            return
        turns = self.job_store.load_script(self.job_id) or build_turn_states(script)
        by_index: dict[int, str] = {}
        for item in audio_files:
            name = Path(item).name
            try:
                by_index[int(name[:3])] = name
            except (ValueError, IndexError):
                continue
        for turn in turns:
            name = by_index.get(turn.index)
            if not name:
                continue
            turn.audio_file = f"audio/{name}"
            turn.duration_ms = AudioGenerationService.read_duration_ms(
                self.job_store.resolve_artifact(self.job_id, turn.audio_file)
            )
            turn.status = TurnStatus.READY
            turn.updated_at = now_iso()
        self.job_store.save_script(self.job_id, turns)
        self._job_update(counts={**self._job_counts_from_turns(turns), "tts_calls": len(audio_files)})

    def _save_podcast(self, podcast_file: str | None) -> None:
        """记录最终播客文件。"""
        if not self._has_job() or not podcast_file:
            return
        self._job_update(
            status=JobStatus.DONE,
            stage=JobStage.DONE,
            artifacts={**self._job_artifacts(), "podcast": "podcast.mp3"},
            podcast_stale=False,
            error=None,
        )

    def _job_counts(self, state: SummaryState) -> dict[str, int]:
        """从状态提取计数。"""
        try:
            record = self.job_store.load(self.job_id)
            existing = dict(record.counts)
        except Exception:
            existing = {}
        existing["tasks"] = len(state.todo_items)
        return existing

    def _job_counts_from_turns(self, turns: list[Any]) -> dict[str, int]:
        """从脚本 turn 提取计数。"""
        try:
            record = self.job_store.load(self.job_id)
            existing = dict(record.counts)
        except Exception:
            existing = {}
        existing["turns"] = len(turns)
        return existing

    def _job_artifacts(self) -> dict[str, Any]:
        """读取现有产物清单。"""
        try:
            return dict(self.job_store.load(self.job_id).artifacts)
        except Exception:
            return {}

    def _serialize_task(self, task: TodoItem) -> dict[str, Any]:
        """将任务数据类转换为前端可序列化的字典。"""
        return {
            "id": task.id,
            "title": task.title,
            "intent": task.intent,
            "query": task.query,
            "status": task.status,
            "summary": task.summary,
            "sources_summary": task.sources_summary,
            "note_id": task.note_id,
            "note_path": task.note_path,
            "stream_token": task.stream_token,
        }
