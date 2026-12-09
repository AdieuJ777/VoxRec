"""静态守卫：同步端点与已删除的死代码不得重新出现。"""

# ruff: noqa: E402

from __future__ import annotations

import re
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
SRC = BACKEND_ROOT / "src"
REPO_ROOT = BACKEND_ROOT.parent


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def main() -> None:
    main_py = _read(SRC / "main.py")
    assert '@app.post("/research"' not in main_py, "同步 /research 端点不得重新出现"
    assert '@app.post("/research/stream"' in main_py, "流式入口必须保留"

    agent_py = _read(SRC / "agent.py")
    agent_lines = len(agent_py.splitlines())
    assert agent_lines < 600, f"agent.py 应保持编排层规模，当前 {agent_lines} 行"

    for path in [SRC / "agent.py", *sorted((SRC / "pipeline").glob("*.py"))]:
        text = _read(path)
        assert "ToolCallTracker" not in text, f"{path.name} 不得引用 ToolCallTracker"
        assert "_drain_tool_events" not in text, f"{path.name} 不得引用 _drain_tool_events"

    assert not (SRC / "services" / "tool_events.py").exists(), "tool_events.py 已删除"

    api_ts = _read(REPO_ROOT / "frontend" / "src" / "services" / "api.ts")
    bare_research = re.findall(r'["\'`]/research["\'`]', api_ts)
    assert not bare_research, "前端不得再调用同步 /research"

    for module in ("research", "report", "script", "audio", "notes", "job_hooks"):
        assert (SRC / "pipeline" / f"{module}.py").exists(), f"缺少 pipeline/{module}.py"

    config_py = _read(SRC / "config.py")
    assert "DDG" not in config_py, "SearchAPI.DDG 已删除"
    assert not (SRC / "services" / "notes.py").exists(), "services/notes.py 已删除"
    summarizer_py = _read(SRC / "services" / "summarizer.py")
    assert "build_note_guidance" not in summarizer_py, "笔记工具指引已移除"

    for manifest in ("pyproject.toml", "requirements.txt"):
        text = _read(BACKEND_ROOT / manifest)
        assert "ddgs" not in text, f"{manifest} 不得再声明 ddgs"
        assert "huggingface" not in text, f"{manifest} 不得再声明 huggingface-hub"

    sys.stdout.write(f"✅ 重构收口守卫通过（agent.py {agent_lines} 行）\n")


if __name__ == "__main__":
    main()
