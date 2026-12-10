"""离线验证 run_stream 的阶段顺序与短路行为（SSE 编排契约）。"""

# ruff: noqa: E402

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path
from threading import Event, Lock
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(BACKEND_ROOT / "src"))

from agent import DeepResearchAgent
from config import Configuration
from errors import VoxRecError


def _build_agent() -> DeepResearchAgent:
    agent = object.__new__(DeepResearchAgent)
    agent.config = Configuration.from_env({"llm_api_key": "fake-key"})
    agent.job_store = None
    agent.job_id = None
    agent.memory_manager = None
    agent._cancel_event = Event()
    agent._outline_action_event = Event()
    agent._outline_action_lock = Lock()
    agent._outline_action = None
    agent._waiting_for_outline_confirmation = False
    return agent


def _phases(agent: DeepResearchAgent, *, script_turns: int = 2) -> None:
    def research(state: Any, *, historical_context: str = "") -> Iterator[dict[str, Any]]:
        yield {"type": "research", "context": historical_context}

    def refine(state: Any) -> Iterator[dict[str, Any]]:
        yield {"type": "refine"}

    def report(state: Any) -> Iterator[dict[str, Any]]:
        yield {"type": "report"}

    def script(state: Any) -> Iterator[dict[str, Any]]:
        yield {"type": "script"}
        return script_turns

    def audio(state: Any, turns: int) -> Iterator[dict[str, Any]]:
        yield {"type": "audio", "turns": turns}

    agent._stream_research_phase = research  # type: ignore[method-assign]
    agent._stream_refine_phase = refine  # type: ignore[method-assign]
    agent._stream_report_phase = report  # type: ignore[method-assign]
    agent._stream_script_phase = script  # type: ignore[method-assign]
    agent._stream_audio_phase = audio  # type: ignore[method-assign]


def _assert_full_sequence() -> None:
    agent = _build_agent()
    _phases(agent)
    events = list(agent.run_stream("测试主题"))
    assert [event["type"] for event in events] == [
        "status",
        "research",
        "refine",
        "report",
        "script",
        "audio",
        "done",
    ], events
    assert events[-2]["turns"] == 2


def _assert_zero_script_stops_before_audio() -> None:
    agent = _build_agent()
    _phases(agent, script_turns=0)
    events = list(agent.run_stream("测试主题"))
    kinds = [event["type"] for event in events]
    assert kinds == ["status", "research", "refine", "report", "script", "done"], kinds


def _assert_cancel_after_research() -> None:
    agent = _build_agent()

    def research(state: Any, *, historical_context: str = "") -> Iterator[dict[str, Any]]:
        agent._cancel_event.set()
        yield {"type": "research"}

    agent._stream_research_phase = research  # type: ignore[method-assign]
    events = list(agent.run_stream("测试主题"))
    assert [event["type"] for event in events] == ["status", "research", "cancelled"], events


def _assert_report_error_stops_stream() -> None:
    agent = _build_agent()
    _phases(agent)

    def failing_report(state: Any) -> Iterator[dict[str, Any]]:
        raise VoxRecError("报告失败")
        yield  # pragma: no cover

    agent._stream_report_phase = failing_report  # type: ignore[method-assign]
    events = list(agent.run_stream("测试主题"))
    kinds = [event["type"] for event in events]
    assert kinds == ["status", "research", "refine", "error"], kinds
    assert events[-1]["detail"] == "报告失败"


def main() -> None:
    _assert_full_sequence()
    _assert_zero_script_stops_before_audio()
    _assert_cancel_after_research()
    _assert_report_error_stops_stream()
    sys.stdout.write("✅ SSE 阶段顺序与短路行为通过\n")


if __name__ == "__main__":
    main()
