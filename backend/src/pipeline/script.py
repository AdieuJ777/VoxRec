"""脚本阶段：节目蓝图与双人对谈脚本。"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from errors import ScriptError
from jobs.models import JobStage
from models import SummaryState


class ScriptPhaseMixin:
    """脚本阶段：节目蓝图与双人对谈脚本。"""

    def _stream_script_phase(self, state: SummaryState) -> Iterator[dict[str, Any] | int]:
        """
        Phase 3: 将报告转化为播客脚本。

        Yields 流式事件，最终 return 脚本轮次数 (int)。
        """
        self._job_update(stage=JobStage.SCRIPT)
        yield {
            "type": "stage_change",
            "stage": "script",
            "message": "正在将研究报告转化为双人对谈播客脚本...",
        }
        yield {"type": "log", "message": f"正在调用 {self.config.active_llm_model()} 模型生成播客脚本..."}
        if self.config.enable_script_blueprint:
            yield {"type": "log", "message": "脚本策划专家正在规划节目蓝图，并创作 Host (苏打) 与 Guest (茉莉) 的对话..."}
        else:
            yield {"type": "log", "message": "快速模式跳过节目蓝图，直接生成短播客对话脚本..."}

        if self.is_cancelled():
            return
        blueprint = None
        if self.config.enable_script_blueprint:
            blueprint_result = self.director.dispatch(
                "writer",
                {"action": "blueprint", "state": state},
            )
            blueprint = blueprint_result.data.get("blueprint") if blueprint_result.success else None
        if blueprint:
            yield {
                "type": "podcast_blueprint",
                "blueprint": blueprint,
                "section_count": len(blueprint.get("sections", []) or []),
            }
            yield {
                "type": "log",
                "message": f"节目蓝图已生成：{blueprint.get('title', '未命名节目')}",
            }

        if self.is_cancelled():
            return
        script_result = self.director.dispatch(
            "writer",
            {
                "action": "script",
                "state": state,
                "blueprint": blueprint,
            },
        )
        if not script_result.success:
            raise ScriptError("脚本生成失败：模型未返回合法播客脚本，已停止后续音频生成。")

        script = script_result.data.get("script", [])
        if self.is_cancelled():
            return
        state.podcast_script = script

        script_turns = len(script) if script else 0
        if script_turns == 0:
            raise ScriptError("脚本生成失败：模型返回空脚本，已停止后续音频生成。")

        self._save_script(state, script, blueprint)

        yield {"type": "log", "message": f"脚本生成完成，共 {script_turns} 轮对话"}
        yield {
            "type": "podcast_script",
            "script": script,
            "turns": script_turns,
        }

        return script_turns  # type: ignore[return-value]
