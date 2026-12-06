"""验证研究阶段的 SSE 事件与状态变更（离线）。"""

# ruff: noqa: E402

from __future__ import annotations

import sys
from pathlib import Path
from threading import Event, Lock
from types import SimpleNamespace

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(BACKEND_ROOT / "src"))

from agent import DeepResearchAgent
from config import Configuration
from models import SummaryState, TodoItem


class FakeDirector:
    """按 action 返回固定的规划、检索与总结结果。"""

    def __init__(self) -> None:
        self._lock = Lock()
        self.calls: list[tuple[str, str]] = []

    def dispatch(self, agent_name: str, context: dict) -> SimpleNamespace:
        action = str(context.get("action", ""))
        with self._lock:
            self.calls.append((agent_name, action))
        if (agent_name, action) == ("planner", "plan"):
            return SimpleNamespace(
                success=True,
                data={
                    "tasks": [
                        TodoItem(id=1, title="任务一", intent="意图一", query="查询一"),
                        TodoItem(id=2, title="任务二", intent="意图二", query="查询二"),
                    ]
                },
            )
        if (agent_name, action) == ("planner", "analyze"):
            return SimpleNamespace(
                success=True,
                data={
                    "should_continue": False,
                    "reason": "信息饱和，无需补充检索",
                    "new_tasks": [],
                },
            )
        if (agent_name, action) == ("researcher", "search"):
            return SimpleNamespace(
                success=True,
                data={
                    "search_payload": {"results": [{"title": "结果一"}, {"title": "结果二"}]},
                    "notices": ["检索提示"],
                    "backend": "tavily",
                    "sources_summary": "- [来源](https://example.com)",
                    "research_context": "上下文内容",
                },
            )
        if (agent_name, action) == ("researcher", "summarize_stream"):
            return SimpleNamespace(
                success=True,
                data={
                    "summary_stream": iter(["## 总结\n", "- 研究发现 A\n", "- 研究发现 B"]),
                    "summary_getter": lambda: "## 总结\n- 研究发现 A\n- 研究发现 B",
                },
            )
        raise AssertionError(f"unexpected dispatch: {agent_name}/{action}")


def _build_agent() -> DeepResearchAgent:
    agent = object.__new__(DeepResearchAgent)
    agent.config = Configuration.from_env(
        {
            "llm_api_key": "fake-key",
            "enable_notes": False,
            "max_research_refine_rounds": 1,
            "search_api": "tavily",
        }
    )
    agent.director = FakeDirector()
    agent.note_tool = None
    agent.job_store = None
    agent.job_id = None
    agent._state_lock = Lock()
    agent._cancel_event = Event()
    return agent


def main() -> None:
    agent = _build_agent()
    state = SummaryState(research_topic="测试主题")

    events = list(agent._stream_research_phase(state, historical_context=""))
    kinds = [event["type"] for event in events]

    assert kinds.count("todo_list") == 1, kinds
    assert kinds.count("search_query") == 2, kinds
    assert kinds.count("sources") == 2, kinds
    assert kinds.count("task_summary_chunk") == 6, kinds
    assert kinds.count("task_findings") == 2, kinds
    assert kinds.count("status") == 2, kinds
    assert [e["status"] for e in events if e["type"] == "task_status"].count("completed") == 2
    assert [e["status"] for e in events if e["type"] == "task_status"].count("in_progress") == 2

    assert [task.status for task in state.todo_items] == ["completed", "completed"]
    assert state.todo_items[0].summary == "## 总结\n- 研究发现 A\n- 研究发现 B"
    assert len(state.web_research_results) == 2
    assert len(state.sources_gathered) == 2
    assert state.research_loop_count == 2

    refine_events = list(agent._stream_refine_phase(state))
    refine_kinds = [event["type"] for event in refine_events]
    assert [kind for kind in refine_kinds if kind.startswith("refine_")] == [
        "refine_round",
        "refine_saturation",
    ], refine_kinds
    saturation = next(event for event in refine_events if event["type"] == "refine_saturation")
    assert "信息饱和" in saturation["message"]

    findings = agent._extract_key_findings(
        "- 要点一：市场规模持续扩大\n- 要点二：技术路线尚未收敛\n- 要点三：成本仍在下降\n- 要点四：不应被截取"
    )
    assert findings == [
        "要点一：市场规模持续扩大",
        "要点二：技术路线尚未收敛",
        "要点三：成本仍在下降",
    ], findings

    sys.stdout.write("✅ 研究阶段事件与状态变更通过\n")


if __name__ == "__main__":
    main()
