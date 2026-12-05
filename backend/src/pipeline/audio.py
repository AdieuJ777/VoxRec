"""音频阶段：逐句 TTS 与整期合成。"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread
from typing import Any

from errors import AudioSynthesisError
from jobs.models import JobStage, JobStatus
from models import SummaryState

logger = logging.getLogger(__name__)

class AudioPhaseMixin:
    """音频阶段：逐句 TTS 与整期合成。"""

    def _stream_audio_phase(self, state: SummaryState, script_turns: int) -> Iterator[dict[str, Any]]:
        """Phase 4: TTS 音频生成 + FFmpeg 合成。"""
        script = state.podcast_script
        self._job_update(status=JobStatus.AUDIO_GENERATING, stage=JobStage.AUDIO)

        yield {
            "type": "stage_change",
            "stage": "audio",
            "message": "正在调用 TTS 语音引擎生成音频...",
        }

        if self._has_job():
            task_id = self.job_id
            audio_dir: Path | None = self.job_store.audio_dir(self.job_id)
        else:
            task_id = f"task_{state.report_note_id}" if state.report_note_id else "task_default"
            audio_dir = None

        # 使用队列实现实时流式音频进度
        audio_event_queue: Queue[dict[str, Any]] = Queue()
        audio_result: list = []
        audio_error: list = []
        cancel_audio = Event()

        def audio_progress_callback(current: int, total: int, role: str, preview: str) -> bool:
            """将进度事件放入队列以实现实时更新。"""
            if self.is_cancelled() or cancel_audio.is_set():
                return False
            audio_event_queue.put({
                "type": "audio_progress",
                "current": current,
                "total": total,
                "role": role,
                "preview": preview,
                "message": f"[TTS {current}/{total}] {role} 语音生成成功",
            })
            return True

        def run_audio_generation() -> None:
            """在单独线程中运行音频生成。"""
            try:
                files = self.audio_generator.generate_audio(
                    script, task_id, audio_progress_callback,
                    cancel_event=self._cancel_event,
                    output_dir=audio_dir,
                )
                audio_result.append(files)
            except Exception as e:
                if not self.is_cancelled():
                    audio_error.append(str(e))
            finally:
                audio_event_queue.put({"type": "_audio_done"})

        yield {"type": "log", "message": f"准备为 {script_turns} 段对话生成语音..."}
        yield {
            "type": "audio_start",
            "total": script_turns,
            "message": f"开始生成 {script_turns} 段语音",
        }

        audio_thread = Thread(target=run_audio_generation, daemon=True)
        audio_thread.start()

        # 实时流式传输进度事件
        while True:
            if self.is_cancelled():
                cancel_audio.set()
                yield {"type": "cancelled", "message": "研究任务已取消"}
                audio_thread.join(timeout=2.0)
                return
            try:
                event = audio_event_queue.get(timeout=0.1)
                if event.get("type") == "_audio_done":
                    break
                yield event
                if event.get("type") == "audio_progress":
                    yield {
                        "type": "log",
                        "message": f"[TTS {event['current']}/{event['total']}] {event['role']} 语音已完成",
                    }
            except Empty:
                continue

        audio_thread.join(timeout=5.0)

        if self.is_cancelled():
            yield {"type": "cancelled", "message": "研究任务已取消"}
            return

        audio_files = audio_result[0] if audio_result else []
        audio_count = len(audio_files) if audio_files else 0
        self._save_audio_metadata(script or [], audio_files)

        if audio_error:
            yield {"type": "log", "message": f"音频生成出错: {audio_error[0]}"}

        yield {"type": "log", "message": f"语音生成完成，成功 {audio_count}/{script_turns} 段"}
        yield {
            "type": "audio_generated",
            "files": audio_files,
            "count": audio_count,
        }

        # 合成播客
        yield {
            "type": "stage_change",
            "stage": "synthesis",
            "message": "正在合成完整播客音频文件...",
        }

        if self.is_cancelled():
            yield {"type": "cancelled", "message": "研究任务已取消"}
            return

        yield {"type": "log", "message": "使用 FFmpeg 拼接所有语音片段..."}
        podcast_output = (
            self.job_store.podcast_path(self.job_id) if self._has_job() else None
        )
        try:
            podcast_file = self.podcast_synthesizer.synthesize_podcast(
                audio_files,
                task_id,
                cancel_check=self.is_cancelled,
                output_path=podcast_output,
            )
        except AudioSynthesisError as exc:
            yield {"type": "error", "detail": str(exc)}
            return
        if podcast_file:
            self._save_podcast(podcast_file)
            yield {
                "type": "podcast_ready",
                "file": podcast_file,
                "job_id": self.job_id,
                "url": f"/output/jobs/{self.job_id}/podcast.mp3" if self._has_job() else None,
            }
            yield {"type": "log", "message": f"播客文件生成成功: {podcast_file}"}
        else:
            yield {"type": "log", "message": "播客合成已跳过（无有效音频片段或已取消）"}
