"""验证报告阶段的生成、精炼与失败短路（离线）。"""

# ruff: noqa: E402

from __future__ import annotations

import sys
from pathlib import Path
from threading import Event
from types import SimpleNamespace

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(BACKEND_ROOT / "src"))

from agent import DeepResearchAgent
from config import Configuration
from errors import ReportError
from models import SummaryState


class FakeDirector:
    """按顺序返回报告初稿、审稿意见与修改稿。"""

    def __init__(self, draft: str, verdicts: list[str]) -> None:
        self._draft = draft
        self._verdicts = list(verdicts)
        self.calls: list[tuple[str, str]] = []

    def dispatch(self, agent_name: str, context: dict) -> SimpleNamespace:
        action = str(context.get("action", ""))
        self.calls.append((agent_name, action))
        if (agent_name, action) == ("writer", "report"):
            return SimpleNamespace(success=True, data={"report": self._draft})
        if agent_name == "critic":
            verdict = self._verdicts.pop(0)
            return SimpleNamespace(
                success=True,
                data={
                    "overall_score": 9 if verdict == "pass" else 6,
                    "issues": [] if verdict == "pass" else [
                        {"dimension": "证据", "description": "论据单薄", "suggestion": "补充案例"}
                    ],
                    "strengths": ["结构清晰"],
                    "verdict": verdict,
                },
            )
        if (agent_name, action) == ("writer", "revise"):
            return SimpleNamespace(success=True, data={"report": "修改稿：补充了案例与数据。"})
        raise AssertionError(f"unexpected dispatch: {agent_name}/{action}")


def _build_agent(director: FakeDirector, max_rounds: int = 2) -> DeepResearchAgent:
    agent = object.__new__(DeepResearchAgent)
    agent.config = Configuration.from_env(
        {
            "llm_api_key": "fake-key",
            "enable_notes": False,
            "require_report_outline_confirmation": False,
            "enable_report_outline": False,
            "max_report_refine_rounds": max_rounds,
        }
    )
    agent.director = director
    agent.note_tool = None
    agent.memory_manager = None
    agent.job_store = None
    agent.job_id = None
    agent._cancel_event = Event()
    return agent


def _run(director: FakeDirector, max_rounds: int = 2):
    agent = _build_agent(director, max_rounds=max_rounds)
    state = SummaryState(research_topic="测试主题")
    state.todo_items = []
    events = list(agent._stream_report_phase(state))
    return agent, state, events


def _assert_refine_flow() -> None:
    director = FakeDirector("初稿：只有结论。", ["needs_revision", "pass"])
    _, state, events = _run(director)

    final = next(event for event in events if event["type"] == "final_report")
    assert final["report"] == "修改稿：补充了案例与数据。"
    assert state.structured_report == final["report"]

    refine_phases = [e["phase"] for e in events if e["type"] == "report_refine"]
    assert refine_phases == ["critique", "result", "critique", "result"], refine_phases
    assert [call for call in director.calls] == [
        ("writer", "report"),
        ("critic", ""),
        ("writer", "revise"),
        ("critic", ""),
    ], director.calls

    stage_events = [e for e in events if e["type"] == "stage_change"]
    assert stage_events[0]["stage"] == "report"


def _assert_pass_flow() -> None:
    director = FakeDirector("初稿：结构完整。", ["pass"])
    _, state, events = _run(director, max_rounds=2)

    final = next(event for event in events if event["type"] == "final_report")
    assert final["report"] == "初稿：结构完整。"
    assert state.structured_report == "初稿：结构完整。"
    assert [call for call in director.calls] == [("writer", "report"), ("critic", "")]
    assert [e["phase"] for e in events if e["type"] == "report_refine"] == ["critique", "result"]


def _assert_failure_flow() -> None:
    director = FakeDirector("", ["pass"])
    try:
        _run(director)
    except ReportError as exc:
        assert "报告生成失败" in str(exc)
    else:
        raise AssertionError("空报告应触发 ReportError")
    assert [call for call in director.calls] == [("writer", "report")]


def main() -> None:
    _assert_refine_flow()
    _assert_pass_flow()
    _assert_failure_flow()
    sys.stdout.write("✅ 报告阶段生成、精炼与失败短路通过\n")


if __name__ == "__main__":
    main()
