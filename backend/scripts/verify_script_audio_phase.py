"""验证脚本与音频阶段的事件、返回值和失败短路（离线）。"""

# ruff: noqa: E402

from __future__ import annotations

import sys
from collections.abc import Generator
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(BACKEND_ROOT / "src"))

from agent import DeepResearchAgent
from config import Configuration
from errors import AudioSynthesisError, ScriptError
from models import SummaryState

SCRIPT = [
    {"role": "Host", "content": "欢迎收听。"},
    {"role": "Guest", "content": "今天聊聊测试。"},
]
BLUEPRINT = {
    "title": "测试节目",
    "sections": [{"segment_title": "开场"}],
}


def _consume(gen: Generator[dict[str, Any], None, Any]) -> tuple[list[dict[str, Any]], Any]:
    events: list[dict[str, Any]] = []
    while True:
        try:
            events.append(next(gen))
        except StopIteration as exc:
            return events, exc.value


def _build_agent(**overrides: Any) -> DeepResearchAgent:
    agent = object.__new__(DeepResearchAgent)
    settings = {
        "llm_api_key": "fake-key",
        "enable_notes": False,
        "enable_script_blueprint": True,
    }
    settings.update(overrides)
    agent.config = Configuration.from_env(settings)
    agent.job_store = None
    agent.job_id = None
    agent.note_tool = None
    agent.memory_manager = None
    agent._cancel_event = Event()
    return agent


class FakeScriptDirector:
    """返回固定蓝图与脚本，并记录调用参数。"""

    def __init__(self, script: list[dict[str, str]], success: bool = True) -> None:
        self._script = script
        self._success = success
        self.calls: list[tuple[str, str]] = []

    def dispatch(self, agent_name: str, context: dict) -> SimpleNamespace:
        action = str(context.get("action", ""))
        self.calls.append((agent_name, action))
        if action == "blueprint":
            return SimpleNamespace(success=True, data={"blueprint": BLUEPRINT})
        if action == "script":
            return SimpleNamespace(
                success=self._success,
                data={"script": list(self._script)},
            )
        raise AssertionError(f"unexpected dispatch: {agent_name}/{action}")


def _assert_script_with_blueprint() -> None:
    agent = _build_agent()
    director = FakeScriptDirector(SCRIPT)
    agent.director = director
    state = SummaryState(research_topic="测试主题")
    state.structured_report = "测试报告"

    events, turns = _consume(agent._stream_script_phase(state))
    kinds = [event["type"] for event in events]

    assert turns == 2, turns
    assert "podcast_blueprint" in kinds, kinds
    assert "podcast_script" in kinds, kinds
    assert [call for call in director.calls] == [("writer", "blueprint"), ("writer", "script")]
    assert state.podcast_script == SCRIPT
    script_event = next(event for event in events if event["type"] == "podcast_script")
    assert script_event["turns"] == 2
    assert script_event["script"] == SCRIPT


def _assert_script_without_blueprint() -> None:
    agent = _build_agent(enable_script_blueprint=False)
    director = FakeScriptDirector(SCRIPT)
    agent.director = director
    state = SummaryState(research_topic="测试主题")
    state.structured_report = "测试报告"

    events, turns = _consume(agent._stream_script_phase(state))
    assert turns == 2
    assert "podcast_blueprint" not in [event["type"] for event in events]
    assert [call for call in director.calls] == [("writer", "script")]


def _assert_script_failures() -> None:
    for script, success in (([], True), (SCRIPT, False)):
        agent = _build_agent()
        agent.director = FakeScriptDirector(script, success=success)
        state = SummaryState(research_topic="测试主题")
        state.structured_report = "测试报告"
        try:
            _consume(agent._stream_script_phase(state))
        except ScriptError as exc:
            assert "脚本生成失败" in str(exc)
        else:
            raise AssertionError("脚本失败应触发 ScriptError")


class FakeAudioGenerator:
    """按回调上报两段语音并返回文件列表。"""

    def generate_audio(
        self,
        script: list[dict[str, str]],
        task_id: str,
        progress_callback: Any = None,
        **kwargs: Any,
    ) -> list[str]:
        for index, turn in enumerate(script, start=1):
            if progress_callback:
                progress_callback(index, len(script), turn["role"], turn["content"])
        return [f"audio/{index:03d}_{turn['role'].lower()}.wav" for index, turn in enumerate(script, start=1)]


class FakeSynthesizer:
    """返回固定成片路径，或按需抛错。"""

    def __init__(self, fail: bool = False) -> None:
        self._fail = fail

    def synthesize_podcast(self, *args: Any, **kwargs: Any) -> str | None:
        if self._fail:
            raise AudioSynthesisError("合成失败")
        return "output/jobs/fake/podcast.mp3"


def _run_audio(fail: bool = False) -> list[dict[str, Any]]:
    agent = _build_agent()
    agent.audio_generator = FakeAudioGenerator()
    agent.podcast_synthesizer = FakeSynthesizer(fail=fail)
    state = SummaryState(research_topic="测试主题")
    state.podcast_script = list(SCRIPT)
    return list(agent._stream_audio_phase(state, len(SCRIPT)))


def _assert_audio_flow() -> None:
    events = _run_audio()
    kinds = [event["type"] for event in events]

    assert kinds.count("audio_progress") == 2, kinds
    assert kinds.count("audio_generated") == 1, kinds
    assert kinds.count("podcast_ready") == 1, kinds
    stages = [event["stage"] for event in events if event["type"] == "stage_change"]
    assert stages == ["audio", "synthesis"], stages

    generated = next(event for event in events if event["type"] == "audio_generated")
    assert generated["count"] == 2
    ready = next(event for event in events if event["type"] == "podcast_ready")
    assert ready["file"] == "output/jobs/fake/podcast.mp3"


def _assert_synthesis_failure() -> None:
    events = _run_audio(fail=True)
    kinds = [event["type"] for event in events]
    assert "podcast_ready" not in kinds
    error = next(event for event in events if event["type"] == "error")
    assert "合成失败" in error["detail"]


def main() -> None:
    _assert_script_with_blueprint()
    _assert_script_without_blueprint()
    _assert_script_failures()
    _assert_audio_flow()
    _assert_synthesis_failure()
    sys.stdout.write("✅ 脚本与音频阶段事件、返回值与失败短路通过\n")


if __name__ == "__main__":
    main()
