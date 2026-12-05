"""报告阶段：大纲确认、报告生成与 Self-Refine 精炼。"""

from __future__ import annotations

import logging
import time
from collections.abc import Generator, Iterator
from typing import Any

from errors import ReportError
from jobs.models import JobStage, JobStatus
from models import SummaryState
from services.reporter import is_report_generation_failure

logger = logging.getLogger(__name__)

class ReportPhaseMixin:
    """报告阶段：大纲确认、报告生成与 Self-Refine 精炼。"""

    def _stream_report_phase(self, state: SummaryState) -> Iterator[dict[str, Any]]:
        """Phase 2: 生成深度研究报告（含 Self-Refine 精炼）。"""
        self._job_update(status=JobStatus.REPORTING, stage=JobStage.REPORT)
        yield {
            "type": "stage_change",
            "stage": "report",
            "message": "所有研究任务已完成，正在撰写深度研究报告...",
        }
        yield {"type": "log", "message": f"正在调用 {self.config.active_llm_model()} 模型撰写深度报告..."}

        if self.is_cancelled():
            return

        outline = None
        if self.config.require_report_outline_confirmation and self.config.enable_report_outline:
            outline = yield from self._stream_report_outline_review(state)
            if self.is_cancelled():
                return

        report, refine_events = self._generate_report_via_agents_stream(state, outline=outline)

        if self.is_cancelled():
            return

        # 输出精炼过程中的事件
        yield from refine_events

        state.structured_report = report
        state.running_summary = report
        self._save_report(state, report, outline)
        yield {"type": "log", "message": f"报告撰写完成，共 {len(report)} 字符"}

        if self.is_cancelled():
            return

        note_event = self._persist_final_report(state, report)
        if note_event:
            self._job_update(note_id=note_event.get("note_id"))
            yield note_event

        # 保存研究记忆（长期记忆）
        if self.memory_manager:
            memory_id = self.memory_manager.save_research_memory(state)
            if memory_id:
                yield {"type": "log", "message": f"📚 [MEMORY] 研究记忆已保存: {memory_id}"}

        yield {
            "type": "final_report",
            "report": report,
            "note_id": state.report_note_id,
            "note_path": state.report_note_path,
        }

    def _stream_report_outline_review(
        self,
        state: SummaryState,
    ) -> Generator[dict[str, Any], None, dict[str, Any] | None]:
        """生成报告大纲并等待用户确认。"""
        max_attempts = max(1, self.config.report_outline_max_attempts)
        attempt = 1
        last_outline: dict[str, Any] | None = None

        while attempt <= max_attempts:
            if self.is_cancelled():
                return None

            yield {
                "type": "log",
                "message": f"正在生成报告大纲（第 {attempt}/{max_attempts} 次），LLM 深度思考中，请稍候...",
            }
            outline = self.reporting.generate_report_outline(state)
            if not outline:
                yield {"type": "log", "message": "报告大纲生成失败，改为直接生成报告"}
                return None

            last_outline = outline
            with self._outline_action_lock:
                self._outline_action = None
                self._waiting_for_outline_confirmation = True
                self._outline_action_event.clear()

            yield {
                "type": "report_outline_review",
                "outline": outline,
                "attempt": attempt,
                "max_attempts": max_attempts,
                "message": "报告大纲已生成，请确认后继续制作，或重新生成大纲。",
            }

            action = self._wait_for_report_outline_action()
            with self._outline_action_lock:
                self._waiting_for_outline_confirmation = False
                self._outline_action = None
                self._outline_action_event.clear()

            if self.is_cancelled():
                return None
            if action == "approve":
                yield {"type": "log", "message": "✅ 已确认报告大纲，继续撰写正式报告"}
                return outline
            if action == "regenerate":
                if attempt >= max_attempts:
                    yield {"type": "log", "message": "已达到重新生成次数上限，使用当前大纲继续"}
                    return outline
                yield {"type": "log", "message": "🔄 用户请求重新生成报告大纲"}
                attempt += 1
                continue

        return last_outline

    def _wait_for_report_outline_action(self) -> str | None:
        """等待前端提交报告大纲动作，同时响应取消和超时。"""
        deadline = time.monotonic() + max(10, self.config.report_outline_timeout_seconds)
        while not self.is_cancelled():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                logger.info("报告大纲确认超时（%d 秒），自动使用当前大纲继续", self.config.report_outline_timeout_seconds)
                return "approve"
            if not self._outline_action_event.wait(timeout=min(0.5, remaining)):
                continue
            with self._outline_action_lock:
                action = self._outline_action
            if action in {"approve", "regenerate"}:
                return action
            self._outline_action_event.clear()
        return None

    def _generate_report_via_agents_stream(
        self,
        state: SummaryState,
        outline: dict[str, Any] | None = None,
    ) -> tuple[str, list[dict[str, Any]]]:
        """通过 Writer/Critic Agent 生成报告，并返回精炼过程事件。"""
        events: list[dict[str, Any]] = []
        report_result = self.director.dispatch(
            "writer",
            {"action": "report", "state": state, "outline": outline},
        )
        current_report = report_result.data.get("report", "") if report_result.success else ""
        if is_report_generation_failure(current_report):
            raise ReportError("报告生成失败：模型返回空报告或失败占位文本，已停止后续播客生成。")
        events.append({"type": "log", "message": f"报告初稿生成完成，共 {len(current_report)} 字符"})

        if not current_report or self.config.max_report_refine_rounds <= 0:
            return current_report, events

        for round_num in range(self.config.max_report_refine_rounds):
            events.append({
                "type": "report_refine",
                "round": round_num + 1,
                "max_rounds": self.config.max_report_refine_rounds,
                "phase": "critique",
                "message": f"CriticAgent 正在评估报告质量（第 {round_num + 1} 轮）...",
            })

            critique_result = self.director.dispatch(
                "critic",
                {"report": current_report, "round": round_num + 1},
            )
            if not critique_result.success:
                events.append({"type": "log", "message": "CriticAgent 评估失败，停止报告精炼"})
                break

            critique = critique_result.data
            verdict = critique.get("verdict", "pass")
            score = critique.get("overall_score", 0)
            issues = critique.get("issues", [])
            events.append({
                "type": "report_refine",
                "round": round_num + 1,
                "max_rounds": self.config.max_report_refine_rounds,
                "phase": "result",
                "score": score,
                "verdict": verdict,
                "issue_count": len(issues),
                "message": f"CriticAgent 评分 {score}/10，发现 {len(issues)} 个问题，判定: {verdict}",
            })

            if verdict == "pass":
                events.append({"type": "log", "message": f"报告质量达标（{score}/10），无需修改"})
                break

            events.append({
                "type": "log",
                "message": f"WriterAgent 根据审稿意见修改报告（{len(issues)} 个问题）...",
            })
            revise_result = self.director.dispatch(
                "writer",
                {
                    "action": "revise",
                    "state": state,
                    "report": current_report,
                    "critique": critique,
                },
            )
            if not revise_result.success:
                events.append({"type": "log", "message": "WriterAgent 修改失败，保留上一版本"})
                break
            revised_report = revise_result.data.get("report", "")
            if is_report_generation_failure(revised_report):
                events.append({"type": "log", "message": "WriterAgent 修改返回失败占位，保留上一版本"})
                break
            current_report = revised_report
            events.append({
                "type": "log",
                "message": f"报告修改完成，当前 {len(current_report)} 字符",
            })

        return current_report, events
