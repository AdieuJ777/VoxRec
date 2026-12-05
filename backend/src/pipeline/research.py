"""研究阶段：规划、并行检索任务与迭代式深度搜索。"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from queue import Empty, Queue
from threading import Thread
from typing import Any

from models import SummaryState, TodoItem

logger = logging.getLogger(__name__)

class ResearchPhaseMixin:
    """研究阶段：规划、并行检索任务与迭代式深度搜索。"""

    def _stream_research_phase(
        self, state: SummaryState, *, historical_context: str = "",
    ) -> Iterator[dict[str, Any]]:
        """Phase 1: 规划任务并行执行搜索 + 总结。"""
        if self.is_cancelled():
            return
        plan_result = self.director.dispatch(
            "planner",
            {
                "action": "plan",
                "state": state,
                "historical_context": historical_context,
            },
        )
        state.todo_items = plan_result.data.get("tasks", []) if plan_result.success else []
        if self.is_cancelled():
            return
        if not state.todo_items:
            fallback_result = self.director.dispatch(
                "planner",
                {"action": "fallback", "state": state},
            )
            state.todo_items = [fallback_result.data["task"]] if fallback_result.success else []

        self._save_plan(state)

        channel_map: dict[int, dict[str, Any]] = {}
        for index, task in enumerate(state.todo_items, start=1):
            token = f"task_{task.id}"
            task.stream_token = token
            channel_map[task.id] = {"step": index, "token": token}

        serialized_tasks = [self._serialize_task(t) for t in state.todo_items]
        logger.info(f"Emitting todo_list event with {len(serialized_tasks)} tasks")
        yield {
            "type": "todo_list",
            "tasks": serialized_tasks,
            "step": 0,
        }

        yield from self._run_parallel_tasks(
            state.todo_items, channel_map, state,
            error_label="Task",
        )
        self._save_research(state)

    def _run_parallel_tasks(
        self,
        tasks: list[TodoItem],
        channel_map: dict[int, dict[str, Any]],
        state: SummaryState,
        *,
        error_label: str = "Task",
    ) -> Iterator[dict[str, Any]]:
        """并行执行任务列表，通过队列流式输出事件。

        Args:
            tasks: 待执行的任务列表。
            channel_map: 任务 ID → {step, token} 映射。
            state: 共享的研究状态。
            error_label: 日志中使用的任务阶段标签。

        Yields:
            除内部 __task_done__ 外的所有事件。
        """
        event_queue: Queue[dict[str, Any]] = Queue()

        def enqueue(
            event: dict[str, Any],
            *,
            task: TodoItem | None = None,
            step_override: int | None = None,
        ) -> None:
            payload = dict(event)
            target_task_id = payload.get("task_id")
            if task is not None:
                target_task_id = task.id
                payload["task_id"] = task.id
            channel = channel_map.get(target_task_id) if target_task_id is not None else None
            if channel:
                payload.setdefault("step", channel["step"])
                payload["stream_token"] = channel["token"]
            if step_override is not None:
                payload["step"] = step_override
            event_queue.put(payload)

        threads: list[Thread] = []

        def worker(task: TodoItem, step: int) -> None:
            try:
                if self.is_cancelled():
                    enqueue({"type": "__task_done__", "task_id": task.id})
                    return
                in_progress_event: dict[str, Any] = {
                    "type": "task_status",
                    "task_id": task.id,
                    "status": "in_progress",
                    "title": task.title,
                    "intent": task.intent,
                    "query": task.query,
                }
                if self.note_tool is not None:
                    in_progress_event["note_id"] = task.note_id
                    in_progress_event["note_path"] = task.note_path
                enqueue(in_progress_event, task=task)
                for event in self._execute_task(state, task, emit_stream=True, step=step):
                    if self.is_cancelled():
                        break
                    enqueue(event, task=task)
            except Exception as exc:
                if not self.is_cancelled():
                    logger.exception("%s execution failed", error_label, exc_info=exc)
                failed_event: dict[str, Any] = {
                    "type": "task_status",
                    "task_id": task.id,
                    "status": "failed",
                    "detail": str(exc),
                    "title": task.title,
                    "intent": task.intent,
                    "query": task.query,
                }
                if self.note_tool is not None:
                    failed_event["note_id"] = task.note_id
                    failed_event["note_path"] = task.note_path
                enqueue(failed_event, task=task)
            finally:
                enqueue({"type": "__task_done__", "task_id": task.id})

        for task in tasks:
            step = channel_map.get(task.id, {}).get("step", 0)
            thread = Thread(target=worker, args=(task, step), daemon=True)
            threads.append(thread)
            thread.start()

        active_workers = len(tasks)
        finished_workers = 0

        try:
            while finished_workers < active_workers:
                try:
                    event = event_queue.get(timeout=0.5)
                except Empty:
                    if self.is_cancelled():
                        logger.info("Research cancelled during task execution")
                        yield {"type": "cancelled", "message": "研究任务已取消"}
                        return
                    continue
                if event.get("type") == "__task_done__":
                    finished_workers += 1
                    continue
                yield event

            while True:
                try:
                    event = event_queue.get_nowait()
                except Empty:
                    break
                if event.get("type") != "__task_done__":
                    yield event
        finally:
            for thread in threads:
                thread.join(timeout=1.0)

    def _stream_refine_phase(self, state: SummaryState) -> Iterator[dict[str, Any]]:
        """Phase 1.5: 迭代式深度搜索（信息饱和检测）。"""
        max_rounds = self.config.max_research_refine_rounds
        if max_rounds <= 0:
            return

        for round_num in range(max_rounds):
            if self.is_cancelled():
                return

            yield {
                "type": "refine_round",
                "round": round_num + 1,
                "max_rounds": max_rounds,
                "message": f"深度搜索分析第 {round_num + 1}/{max_rounds} 轮...",
            }
            yield {"type": "log", "message": f"[深度搜索] 正在分析已有信息完整性（第 {round_num + 1} 轮）..."}

            refine_result = self.director.dispatch(
                "planner",
                {
                    "action": "analyze",
                    "state": state,
                    "current_round": round_num,
                    "max_rounds": max_rounds,
                },
            )
            refine_data = refine_result.data if refine_result.success else {}
            should_continue = bool(refine_data.get("should_continue"))
            reason = str(refine_data.get("reason", "分析失败，停止精炼"))
            new_tasks = refine_data.get("new_tasks", [])

            if not should_continue or not new_tasks:
                budget_limited = self._is_search_budget_limited_reason(reason)
                message_prefix = "搜索预算已用完，进入报告阶段" if budget_limited else "信息饱和"
                yield {
                    "type": "refine_saturation",
                    "round": round_num + 1,
                    "reason": reason,
                    "message": f"{message_prefix}: {reason}",
                }
                yield {"type": "log", "message": f"[深度搜索] {message_prefix}: {reason}"}
                break

            # 将新任务添加到状态中
            yield {"type": "log", "message": f"[深度搜索] 发现信息缺口: {reason}，生成 {len(new_tasks)} 个补充任务"}

            # 为新任务分配 channel 信息
            channel_map: dict[int, dict[str, Any]] = {}
            for index, task in enumerate(new_tasks, start=1):
                token = f"refine_{round_num}_{task.id}"
                task.stream_token = token
                channel_map[task.id] = {"step": len(state.todo_items) + index, "token": token}

            serialized_tasks = [self._serialize_task(t) for t in new_tasks]
            yield {
                "type": "todo_list",
                "tasks": serialized_tasks,
                "step": len(state.todo_items),
                "is_refine": True,
                "round": round_num + 1,
            }

            # 并行执行补充任务
            for task in new_tasks:
                state.todo_items.append(task)
            yield from self._run_parallel_tasks(
                new_tasks, channel_map, state,
                error_label="Refine task",
            )
            self._save_research(state)

            # 智能终止：检查信息重复度
            completed_new = [t for t in new_tasks if t.status == "completed" and t.summary]
            if completed_new:
                gain_result = self.director.dispatch(
                    "planner",
                    {
                        "action": "gain",
                        "state": state,
                        "new_tasks": completed_new,
                    },
                )
                gain = float(gain_result.data.get("gain", 1.0)) if gain_result.success else 1.0
                if gain >= self.config.min_information_gain:
                    yield {
                        "type": "refine_saturation",
                        "round": round_num + 1,
                        "reason": f"信息增益过低（{gain:.0%} 重复），已无新信息",
                        "message": f"智能终止: 信息重复度 {gain:.0%}，终止深度搜索",
                    }
                    yield {"type": "log", "message": f"[深度搜索] 智能终止: 信息重复度 {gain:.0%}，已无新信息"}
                    break
            if round_num == max_rounds - 1:
                budget_reason = "已达到搜索预算上限；如仍存在知识缺口，将在报告中作为待验证问题或局限性呈现。"
                yield {
                    "type": "refine_saturation",
                    "round": round_num + 1,
                    "reason": budget_reason,
                    "message": "搜索预算已用完，进入报告阶段",
                }
                yield {"type": "log", "message": f"[深度搜索] {budget_reason}"}

    @staticmethod
    def _is_search_budget_limited_reason(reason: str) -> bool:
        """判断 refine 停止原因是否来自搜索预算限制，而非真正信息饱和。"""
        budget_keywords = ("最大", "轮次", "预算", "限制", "无法继续", "耗尽", "上限")
        return any(keyword in reason for keyword in budget_keywords)

    def _execute_task(
        self,
        state: SummaryState,
        task: TodoItem,
        *,
        emit_stream: bool,
        step: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        """对单个任务运行搜索 + 总结逻辑。"""
        task.status = "in_progress"

        # 透明化：展示搜索查询
        if emit_stream:
            yield {
                "type": "search_query",
                "task_id": task.id,
                "query": task.query,
                "title": task.title,
                "step": step,
            }

        search_agent_result = self.director.dispatch(
            "researcher",
            {
                "action": "search",
                "state": state,
                "task": task,
            },
        )
        search_data = search_agent_result.data if search_agent_result.success else {}
        search_result = search_data.get("search_payload")
        notices = search_data.get("notices", [])
        backend = search_data.get("backend", self.config.search_api.value)
        task.notices = notices

        if notices and emit_stream:
            for notice in notices:
                if notice:
                    yield {
                        "type": "status",
                        "message": notice,
                        "task_id": task.id,
                        "step": step,
                    }

        if not search_result or not search_result.get("results"):
            task.status = "skipped"
            if emit_stream:
                yield {
                    "type": "task_status",
                    "task_id": task.id,
                    "status": "skipped",
                    "title": task.title,
                    "intent": task.intent,
                    "note_id": task.note_id,
                    "note_path": task.note_path,
                    "step": step,
                }
            return

        sources_summary = str(search_data.get("sources_summary", ""))
        context = str(search_data.get("research_context", ""))

        task.sources_summary = sources_summary

        with self._state_lock:
            state.web_research_results.append(context)
            state.sources_gathered.append(sources_summary)
            state.research_loop_count += 1

        summary_text: str | None = None

        if emit_stream:
            yield {
                "type": "sources",
                "task_id": task.id,
                "latest_sources": sources_summary,
                "raw_context": context,
                "result_count": len(search_result.get("results", [])),
                "step": step,
                "backend": backend,
                "note_id": task.note_id,
                "note_path": task.note_path,
            }

            summary_result = self.director.dispatch(
                "researcher",
                {
                    "action": "summarize_stream",
                    "state": state,
                    "task": task,
                    "research_context": context,
                },
            )
            if not summary_result.success:
                summary_text = "暂无可用信息"
                summary_stream = iter(())

                def summary_getter() -> str:
                    return summary_text
            else:
                summary_stream = summary_result.data["summary_stream"]
                summary_getter = summary_result.data["summary_getter"]
            try:
                for chunk in summary_stream:
                    if chunk:
                        yield {
                            "type": "task_summary_chunk",
                            "task_id": task.id,
                            "content": chunk,
                            "note_id": task.note_id,
                            "step": step,
                        }
            finally:
                summary_text = summary_getter()
        else:
            summary_result = self.director.dispatch(
                "researcher",
                {
                    "action": "summarize",
                    "state": state,
                    "task": task,
                    "research_context": context,
                },
            )
            summary_text = summary_result.data.get("summary", "") if summary_result.success else ""

        task.summary = summary_text.strip() if summary_text else "暂无可用信息"
        task.status = "completed"

        if emit_stream:
            yield {
                "type": "task_status",
                "task_id": task.id,
                "status": "completed",
                "title": task.title,
                "intent": task.intent,
                "summary": task.summary,
                "sources_summary": task.sources_summary,
                "note_id": task.note_id,
                "note_path": task.note_path,
                "step": step,
            }
            # 透明化：提取关键发现展示给用户
            findings = self._extract_key_findings(task.summary)
            if findings:
                yield {
                    "type": "task_findings",
                    "task_id": task.id,
                    "title": task.title,
                    "findings": findings,
                    "step": step,
                }

    @staticmethod
    def _extract_key_findings(summary: str, max_findings: int = 3) -> list[str]:
        """从任务总结中提取关键发现（前 N 个要点）。"""
        if not summary:
            return []

        findings: list[str] = []
        for line in summary.splitlines():
            line = line.strip()
            # 匹配 Markdown 有序/无序列表项
            if line.startswith(("- ", "* ", "+ ")):
                finding = line[2:].strip()
            elif len(line) > 3 and line[0].isdigit() and line[1] in (".", "、", ")"):
                finding = line[2:].strip()
            else:
                continue

            # 去掉 Markdown 格式符号
            finding = finding.replace("**", "").replace("__", "").strip()
            if finding and len(finding) > 5:
                # 截断过长的发现
                if len(finding) > 100:
                    finding = finding[:100] + "..."
                findings.append(finding)

            if len(findings) >= max_findings:
                break

        return findings
