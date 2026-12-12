"""协调深度研究工作流的编排器。"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from threading import Event, Lock
from typing import TYPE_CHECKING, Any

from openai import OpenAI

from config import Configuration
from errors import VoxRecError
from jobs.models import JobStage, JobStatus
from models import SummaryState
from pipeline import (
    AudioPhaseMixin,
    JobHooksMixin,
    NotesMixin,
    ReportPhaseMixin,
    ResearchPhaseMixin,
    ScriptPhaseMixin,
)
from services.audio_generator import AudioGenerationService
from services.audio_synthesizer import PodcastSynthesisService
from services.memory_manager import MemoryManager
from services.note_manager import NoteManager
from services.planner import PlanningService
from services.reporter import ReportingService
from services.script_generator import ScriptGenerationService
from services.summarizer import SummarizationService

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from agents import DirectorAgent
    from jobs.store import JobStore


class DeepResearchAgent(
    ResearchPhaseMixin,
    ReportPhaseMixin,
    ScriptPhaseMixin,
    AudioPhaseMixin,
    NotesMixin,
    JobHooksMixin,
):
    """基于 OpenAI SDK 协调 TODO 驱动的研究工作流。"""

    def __init__(
        self,
        config: Configuration | None = None,
        job_store: JobStore | None = None,
        job_id: str | None = None,
    ) -> None:
        """使用配置和共享工具初始化协调器。"""
        self.config = config or Configuration.from_env()
        self.job_store = job_store
        self.job_id = job_id

        # OpenAI 客户端（模型在每次请求中指定，客户端可共享）
        self._client = self._init_client()
        self.smart_client = self._client
        self.fast_client = self._client

        # 笔记管理器
        self.note_tool = (
            NoteManager(workspace=self.config.notes_workspace)
            if self.config.enable_notes
            else None
        )

        self._state_lock = Lock()
        self._cancel_event = Event()  # 取消信号
        self._outline_action_event = Event()
        self._outline_action_lock = Lock()
        self._outline_action: str | None = None
        self._waiting_for_outline_confirmation = False

        # 服务层（直接注入 OpenAI 客户端；reporter 需要 LLMClient 封装）
        self.planner = PlanningService(self.smart_client, self.config)
        self.summarizer = SummarizationService(self.fast_client, self.config)
        from services.llm import LLMClient
        self.reporting = ReportingService(LLMClient(self.smart_client, self.config), self.config)
        self.script_generator = ScriptGenerationService(self.config)
        self.audio_generator = AudioGenerationService(self.config)
        self.podcast_synthesizer = PodcastSynthesisService(self.config)
        self.memory_manager = MemoryManager(self.config, self.fast_client) if self.config.enable_memory else None

        # 多智能体架构：Director + 专业 Agent
        self.director = self._init_director()

    def cancel(self) -> None:
        """请求取消当前正在执行的研究任务。"""
        logger.info("Cancel requested for research agent")
        self._cancel_event.set()
        self._outline_action_event.set()

    def is_cancelled(self) -> bool:
        """检查当前任务是否已被取消。"""
        return self._cancel_event.is_set()

    def submit_report_outline_action(self, action: str) -> bool:
        """提交报告大纲确认动作。"""
        if action not in {"approve", "regenerate"}:
            return False
        with self._outline_action_lock:
            if not self._waiting_for_outline_confirmation:
                return False
            self._outline_action = action
            self._outline_action_event.set()
            return True

    # ------------------------------------------------------------------
    # 公共 API
    # ------------------------------------------------------------------
    def _init_client(self) -> OpenAI:
        """根据配置创建 OpenAI 客户端。"""
        return OpenAI(
            api_key=self.config.llm_api_key,
            base_url=self.config.llm_base_url,
            timeout=self.config.llm_timeout,
            max_retries=0,
        )

    def _init_director(self) -> DirectorAgent:
        """初始化 DirectorAgent 并注册所有专业 Agent。"""
        from agents import (
            CriticAgent,
            DirectorAgent,
            PlannerAgent,
            ResearcherAgent,
            WriterAgent,
        )

        director = DirectorAgent()
        director.register(PlannerAgent(self.planner))
        director.register(ResearcherAgent(self.summarizer, self.config, self._client))
        director.register(CriticAgent(self.reporting))
        director.register(WriterAgent(self.reporting, self.script_generator))
        logger.info(
            "Director initialized with agents: %s",
            director.registered_agents,
        )
        return director

    def run_stream(self, topic: str) -> Iterator[dict[str, Any]]:
        """
        执行研究工作流并产生增量进度事件（流式模式）。

        此方法使用多线程并行执行研究任务，并通过生成器实时返回进度。
        支持通过 cancel() 方法取消执行。
        """
        # 重置取消状态
        self._cancel_event.clear()
        self._outline_action_event.clear()
        with self._outline_action_lock:
            self._outline_action = None
            self._waiting_for_outline_confirmation = False

        state = SummaryState(research_topic=topic)
        self._job_update(status=JobStatus.RESEARCHING, stage=JobStage.RESEARCH)
        logger.debug("Starting streaming research: topic=%s", topic)
        yield {"type": "status", "message": "初始化研究流程"}

        # 检索相关历史记忆
        historical_context = self._retrieve_historical_context(topic)
        if historical_context:
            yield {"type": "log", "message": "📚 [MEMORY] 已加载相关历史研究记忆"}

        if self.is_cancelled():
            yield {"type": "cancelled", "message": "研究任务已取消"}
            return

        # Phase 1: 规划 + 并行研究
        yield from self._stream_research_phase(state, historical_context=historical_context)
        if self.is_cancelled():
            yield {"type": "cancelled", "message": "研究任务已取消"}
            return

        # Phase 1.5: 迭代式深度搜索（信息饱和检测）
        yield from self._stream_refine_phase(state)
        if self.is_cancelled():
            yield {"type": "cancelled", "message": "研究任务已取消"}
            return

        # Phase 2: 报告生成（含 Self-Refine 精炼）
        try:
            yield from self._stream_report_phase(state)
        except VoxRecError as exc:
            yield {"type": "error", "detail": str(exc)}
            return
        if self.is_cancelled():
            yield {"type": "cancelled", "message": "研究任务已取消"}
            return

        # Phase 3: 播客脚本
        try:
            script_turns = yield from self._stream_script_phase(state)
        except VoxRecError as exc:
            yield {"type": "error", "detail": str(exc)}
            return
        if self.is_cancelled():
            yield {"type": "cancelled", "message": "研究任务已取消"}
            return
        if script_turns == 0:
            yield {"type": "done"}
            return

        # Phase 4: 音频生成 + 合成
        yield from self._stream_audio_phase(state, script_turns)

        yield {"type": "done"}

    # ------------------------------------------------------------------
    # 历史记忆
    # ------------------------------------------------------------------
    def _retrieve_historical_context(self, topic: str) -> str:
        """检索与当前主题相关的历史记忆，格式化为上下文文本。"""
        if not self.memory_manager:
            return ""

        try:
            memories = self.memory_manager.retrieve_relevant_memories(topic, max_results=3)
            if memories:
                return self.memory_manager.format_memories_for_context(memories)
        except Exception as e:
            logger.warning("Failed to retrieve historical memories: %s", e)

        return ""

