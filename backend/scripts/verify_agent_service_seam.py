"""验证 Agent 只通过公开接口调用 Service（D16 契约）。"""

# ruff: noqa: E402

from __future__ import annotations

import inspect
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(BACKEND_ROOT / "src"))

from agents.critic import CriticAgent
from agents.writer import WriterAgent
from models import SummaryState
from services.reporter import ReportingService


class FakeReportingService:
    """只暴露 D16 约定的两个公开能力。"""

    def __init__(self) -> None:
        self.critique_calls: list[str] = []
        self.refine_calls: list[tuple[str, dict]] = []

    def critique_report(self, report: str) -> dict:
        self.critique_calls.append(report)
        return {
            "overall_score": 8,
            "verdict": "needs_revision",
            "issues": [{"dimension": "证据", "description": "论据单薄", "suggestion": "补充案例"}],
            "strengths": ["结构清晰"],
        }

    def refine_report(self, report: str, critique: dict) -> str:
        self.refine_calls.append((report, critique))
        return "修改稿：补充了案例。"


def _assert_public_api() -> None:
    for method in ("critique_report", "refine_report"):
        assert hasattr(ReportingService, method), f"ReportingService 缺少公开方法 {method}"
    assert not hasattr(ReportingService, "_critique_report"), "旧私有方法应已移除"
    assert not hasattr(ReportingService, "_refine_report"), "旧私有方法应已移除"


def _assert_agents_use_public_methods() -> None:
    for module in (CriticAgent, WriterAgent):
        source = inspect.getsource(module)
        assert "._critique_report" not in source, f"{module.__name__} 仍在调私有方法"
        assert "._refine_report" not in source, f"{module.__name__} 仍在调私有方法"


def _assert_critic_adapter() -> None:
    service = FakeReportingService()
    result = CriticAgent(service).execute({"report": "待评估报告"})
    assert result.success is True
    assert result.data["verdict"] == "needs_revision"
    assert result.data["overall_score"] == 8
    assert service.critique_calls == ["待评估报告"]


def _assert_writer_adapter() -> None:
    service = FakeReportingService()
    agent = WriterAgent(reporter=service, script_generator=None)
    critique = {"overall_score": 6, "issues": [{"dimension": "证据"}]}
    result = agent.execute(
        {
            "action": "revise",
            "state": SummaryState(research_topic="测试主题"),
            "report": "初稿",
            "critique": critique,
        }
    )
    assert result.success is True
    assert result.data["report"] == "修改稿：补充了案例。"
    assert service.refine_calls == [("初稿", critique)]


def main() -> None:
    _assert_public_api()
    _assert_agents_use_public_methods()
    _assert_critic_adapter()
    _assert_writer_adapter()
    sys.stdout.write("✅ Agent/Service 公开接口边界通过\n")


if __name__ == "__main__":
    main()
