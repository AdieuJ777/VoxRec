"""通过 HTTP 暴露 DeepResearchAgent 的 FastAPI 入口点。"""

# ruff: noqa: E402

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import shutil
import sys
import tempfile
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

# 将 src/ 加入 sys.path 以便同级模块导入（scripts/ 和 uvicorn 直接运行 main.py 时需要）
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Load .env file from backend root
from dotenv import load_dotenv

_backend_root = Path(__file__).resolve().parent.parent
_env_path = _backend_root / ".env"
if _env_path.exists():
    load_dotenv(_env_path)

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from loguru import logger
from pydantic import BaseModel, Field

from agent import DeepResearchAgent
from config import Configuration
from errors import VoxRecError
from jobs.models import JobStatus
from jobs.service import JobService, JobServiceError

# 添加控制台日志处理程序
logger.add(
    sys.stderr,
    level="INFO",
    format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <4}</level> | <cyan>using_function:{function}</cyan> | <cyan>{file}:{line}</cyan> | <level>{message}</level>",
    colorize=True,
)


class ResearchRequest(BaseModel):
    """触发研究运行的负载。"""

    topic: str = Field(..., description="用户提供的研究主题")
    search_depth: Literal["quick", "deep"] | None = Field(
        default=None,
        description="搜索与报告链路深度：quick 快速，deep 深度",
    )
    podcast_duration: Literal["short", "standard", "long"] = Field(
        default="standard",
        description="播客目标时长：short 短，standard 标准，deep 深度",
    )
    podcast_style: Literal["plain", "professional", "news"] = Field(
        default="plain",
        description="播客表达风格：plain 通俗解释，professional 专业分析，news 新闻播报",
    )
    production_mode: Literal["quick", "deep"] | None = Field(
        default=None,
        description="播客生成模式：quick 快速模式，deep 深度模式",
    )
    enable_intro_bgm: bool | None = Field(
        default=None,
        description="是否启用片头 BGM；为空时使用环境配置",
    )


class OutlineContinueRequest(BaseModel):
    """报告大纲确认动作。"""

    action: Literal["approve", "regenerate"] = Field(..., description="大纲处理动作")


class TurnPatch(BaseModel):
    """单句编辑负载。"""

    content: str | None = Field(default=None, description="台词文本")
    emotion: str | None = Field(default=None, description="情绪标注")
    audio_tag: str | None = Field(default=None, description="音频标签")


class ResumeRequest(BaseModel):
    """续作请求。"""

    from_stage: Literal["audio", "synthesis"] = Field(
        ...,
        alias="from",
        description="从音频阶段补齐，或只重新合成",
    )


class ResumeController:
    """为续作提供与 agent 一致的取消接口。"""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        """请求取消。"""
        self._event.set()

    def is_cancelled(self) -> bool:
        """返回是否已取消。"""
        return self._event.is_set()


class PodcastScript(BaseModel):
    """播客脚本内容模型。"""
    script: str = Field(..., description="生成的播客脚本内容")


class ResearchResponse(BaseModel):
    """包含生成报告和结构化任务的 HTTP 响应。"""

    report_markdown: str = Field(
        ..., description="Markdown 格式的研究报告，包含各个部分"
    )
    todo_items: list[dict[str, Any]] = Field(
        default_factory=list,
        description="带有摘要和来源的结构化待办事项",
    )
    podcast_script: PodcastScript | None = Field(
        default=None,
        description="生成的播客脚本内容",
    )
    podcast_blueprint: dict[str, Any] | None = Field(
        default=None,
        description="生成的播客节目蓝图",
    )


class HealthCheckItem(BaseModel):
    """首页运行前健康检查条目。"""

    id: Literal["backend", "llm", "tts", "search", "ffmpeg", "audio_output"]
    label: str
    status: Literal["ok", "warning", "error"]
    message: str


class HealthCheckResponse(BaseModel):
    """首页运行前健康检查结果。"""

    status: Literal["ok", "warning", "error"]
    blocking: bool
    checks: list[HealthCheckItem]


def _mask_secret(value: str | None, visible: int = 4) -> str:
    """在保持前导和尾随字符的同时，掩盖敏感令牌。"""
    if not value:
        return "unset"

    if len(value) <= visible * 2:
        return "*" * len(value)

    return f"{value[:visible]}...{value[-visible:]}"


def _build_config(payload: ResearchRequest | None = None) -> Configuration:
    overrides: dict[str, Any] = {}
    if payload is not None:
        search_depth = payload.search_depth or payload.production_mode or "deep"
        overrides = Configuration.apply_production_preset(
            search_depth=search_depth,
            podcast_duration=payload.podcast_duration,
            podcast_style=payload.podcast_style,
        )
        if payload.enable_intro_bgm is not None:
            overrides["enable_intro_bgm"] = payload.enable_intro_bgm
    return Configuration.from_env(overrides)


def _check_ffmpeg(config: Configuration) -> HealthCheckItem:
    configured_path = config.ffmpeg_path

    if configured_path:
        path = Path(configured_path)
        if not path.is_absolute():
            return HealthCheckItem(
                id="ffmpeg",
                label="FFmpeg",
                status="error",
                message="FFMPEG_PATH 必须配置为绝对路径",
            )
        if not path.exists():
            return HealthCheckItem(
                id="ffmpeg",
                label="FFmpeg",
                status="error",
                message=f"未找到 FFmpeg 可执行文件：{configured_path}",
            )
        if not os.access(path, os.X_OK):  # noqa: PTH101
            return HealthCheckItem(
                id="ffmpeg",
                label="FFmpeg",
                status="error",
                message=f"FFmpeg 路径不可执行：{configured_path}",
            )
        return HealthCheckItem(
            id="ffmpeg",
            label="FFmpeg",
            status="ok",
            message=f"FFmpeg 可用：{configured_path}",
        )

    detected_path = shutil.which("ffmpeg")
    if not detected_path:
        return HealthCheckItem(
            id="ffmpeg",
            label="FFmpeg",
            status="error",
            message="未配置 FFMPEG_PATH，系统 PATH 中也未找到 ffmpeg",
        )

    return HealthCheckItem(
        id="ffmpeg",
        label="FFmpeg",
        status="ok",
        message=f"FFmpeg 可用：{detected_path}",
    )


def _check_audio_output(config: Configuration) -> HealthCheckItem:
    output_dir = Path(config.audio_output_dir)
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=output_dir, prefix=".healthcheck_", delete=True):
            pass
    except Exception as exc:
        return HealthCheckItem(
            id="audio_output",
            label="音频输出目录",
            status="error",
            message=f"音频输出目录不可写：{exc}",
        )

    return HealthCheckItem(
        id="audio_output",
        label="音频输出目录",
        status="ok",
        message=f"音频输出目录可写：{output_dir}",
    )


def _build_health_response() -> HealthCheckResponse:
    config = Configuration.from_env()

    checks: list[HealthCheckItem] = [
        HealthCheckItem(
            id="backend",
            label="后端服务",
            status="ok",
            message="后端服务已连接",
        )
    ]

    checks.append(
        HealthCheckItem(
            id="llm",
            label="LLM 配置",
            status="ok" if config.llm_api_key else "error",
            message="LLM_API_KEY 已配置" if config.llm_api_key else "缺少 LLM_API_KEY",
        )
    )
    checks.append(
        HealthCheckItem(
            id="tts",
            label="TTS 配置",
            status="ok" if config.tts_api_key else "error",
            message="TTS_API_KEY 已配置" if config.tts_api_key else "缺少 TTS_API_KEY",
        )
    )

    search_key_count = int(bool(config.tavily_api_key)) + int(bool(config.serpapi_api_key))
    if search_key_count == 2:
        search_status: Literal["ok", "warning", "error"] = "ok"
        search_message = "Tavily 和 SerpApi 均已配置"
    elif search_key_count == 1:
        search_status = "warning"
        search_message = "仅配置了一个搜索后端，可运行但混合搜索能力不完整"
    else:
        search_status = "error"
        search_message = "缺少搜索 API Key：TAVILY_API_KEY 和 SERPAPI_API_KEY 至少需要一个"

    checks.append(
        HealthCheckItem(
            id="search",
            label="搜索配置",
            status=search_status,
            message=search_message,
        )
    )
    checks.append(_check_ffmpeg(config))
    checks.append(_check_audio_output(config))

    if any(item.status == "error" for item in checks):
        status: Literal["ok", "warning", "error"] = "error"
    elif any(item.status == "warning" for item in checks):
        status = "warning"
    else:
        status = "ok"

    return HealthCheckResponse(
        status=status,
        blocking=any(item.status == "error" for item in checks),
        checks=checks,
    )


def create_app() -> FastAPI:
    """创建并配置 FastAPI 应用实例。"""
    job_service = JobService()

    # 确保输出目录存在（使用绝对路径，基于 backend 根目录）
    output_dir = _backend_root / "output"
    output_dir.mkdir(parents=True, exist_ok=True)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        """应用生命周期管理：启动时记录配置，关闭时清理资源。"""
        config = Configuration.from_env()
        logger.info(
            "DeepResearch configuration loaded: model=%s base_url=%s search_api=%s "
            "max_loops=%s include_raw_source_content=%s strip_thinking=%s api_key=%s",
            config.active_llm_model(),
            config.llm_base_url or "unset",
            config.search_api.value,
            config.max_web_research_loops,
            config.include_raw_source_content,
            config.strip_thinking_tokens,
            _mask_secret(config.llm_api_key),
        )
        yield  # 应用运行中
        # 关闭时取消所有运行中的 job
        while True:
            job_id = job_service.registry.latest_job_id()
            if not job_id:
                break
            job_service.registry.cancel(job_id)
            job_service.registry.unregister(job_id)

    app = FastAPI(title="VoxRec - 自动播客生成智能体", lifespan=lifespan)

    # 从配置读取 CORS 允许的源，避免生产环境使用通配符
    _startup_config = Configuration.from_env()
    _allowed_origins = [
        origin.strip()
        for origin in _startup_config.cors_origins.split(",")
        if origin.strip()
    ]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_allowed_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # 挂载静态文件目录，用于访问生成的音频文件
    app.mount("/output", StaticFiles(directory=output_dir), name="output")

    @app.get("/healthz")
    def health_check() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/health", response_model=HealthCheckResponse)
    def health_detail() -> HealthCheckResponse:
        """返回首页运行前依赖检查结果，不主动探测外部 API。"""
        return _build_health_response()

    @app.get("/api/audio/latest")
    def get_latest_audio() -> dict[str, Any]:
        """获取最新生成的音频文件（兼容旧目录与 job 目录）。"""
        candidates: list[tuple[Path, str]] = []
        audio_dir = output_dir / "audio"
        if audio_dir.exists():
            for path in audio_dir.glob("podcast_*.mp3"):
                candidates.append((path, f"/output/audio/{path.name}"))
        jobs_dir = output_dir / "jobs"
        if jobs_dir.exists():
            for path in jobs_dir.glob("*/podcast.mp3"):
                candidates.append((path, f"/output/jobs/{path.parent.name}/podcast.mp3"))

        if not candidates:
            return {"file": None, "error": "没有找到音频文件"}

        latest_file, url = max(candidates, key=lambda item: item[0].stat().st_mtime)
        return {"file": latest_file.name, "url": url}

    @app.post("/research", response_model=ResearchResponse)
    def run_research(payload: ResearchRequest) -> ResearchResponse:
        """
        触发同步研究任务。
        
        执行完整的研究流程，并在 HTTP 响应中一次性返回所有结果。
        """
        try:
            config = _build_config(payload)
            agent = DeepResearchAgent(config=config)
            result = agent.run(payload.topic)
        except ValueError as exc:  # Likely due to unsupported configuration
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:  # pragma: no cover - defensive guardrail
            raise HTTPException(status_code=500, detail="Research failed") from exc

        todo_payload = [
            {
                "id": item.id,
                "title": item.title,
                "intent": item.intent,
                "query": item.query,
                "status": item.status,
                "summary": item.summary,
                "sources_summary": item.sources_summary,
                "note_id": item.note_id,
                "note_path": item.note_path,
            }
            for item in result.todo_items
        ]

        # 确保 podcast_script 类型正确，Pydantic 模型需要 PodcastScript 实例
        script_content = ""
        if result.podcast_script:
            if isinstance(result.podcast_script, (list, dict)):
                script_content = json.dumps(result.podcast_script, ensure_ascii=False)
            else:
                script_content = str(result.podcast_script)
        
        podcast_resp = PodcastScript(script=script_content)

        return ResearchResponse(
            report_markdown=(result.report_markdown or result.running_summary or ""),
            todo_items=todo_payload,
            podcast_blueprint=result.podcast_blueprint,
            podcast_script=podcast_resp,
        )

    @app.post("/research/cancel")
    async def cancel_research() -> dict[str, str]:
        """兼容旧前端：取消最近一个运行中的 job。"""
        job_id = job_service.registry.latest_job_id()
        if job_id and job_service.registry.cancel(job_id):
            return {"status": "cancelled", "message": "取消请求已发送", "job_id": job_id}
        return {"status": "no_task", "message": "当前没有正在运行的任务"}

    @app.post("/research/outline/continue")
    async def continue_report_outline(payload: OutlineContinueRequest) -> dict[str, str]:
        """兼容旧前端：把大纲操作转给最近一个 job。"""
        job_id = job_service.registry.latest_job_id()
        runtime = job_service.registry.get(job_id) if job_id else None
        if runtime and not runtime.agent.is_cancelled():
            if runtime.agent.submit_report_outline_action(payload.action):
                return {"status": "accepted", "action": payload.action, "job_id": job_id}
        return {"status": "no_waiting_task"}

    @app.get("/research/jobs")
    def list_jobs(limit: int = 10) -> dict[str, Any]:
        """列出最近的 job。"""
        size = max(1, min(limit, 50))
        payloads = []
        for record in job_service.list_jobs(limit=size):
            item = record.to_dict()
            item["podcast_url"] = (
                f"/output/jobs/{record.job_id}/podcast.mp3"
                if record.artifacts.get("podcast")
                else None
            )
            payloads.append(item)
        return {"jobs": payloads}

    @app.get("/research/jobs/{job_id}")
    def get_job_detail(job_id: str) -> dict[str, Any]:
        """返回 job 状态与可续作阶段。"""
        try:
            record = job_service.get_job(job_id)
            turns = job_service.get_script(job_id)
        except JobServiceError as exc:
            raise _job_http_error(exc) from exc

        resumable = None
        if turns and record.status not in JobStatus.running():
            missing = False
            for turn in turns:
                if not turn.audio_file:
                    missing = True
                    break
                try:
                    path = job_service.store.resolve_artifact(job_id, turn.audio_file)
                except Exception:
                    missing = True
                    break
                if not path.exists():
                    missing = True
                    break
            if missing:
                resumable = "audio"
            elif not job_service.store.podcast_path(job_id).exists():
                resumable = "synthesis"

        return {
            "job": record.to_dict(),
            "artifacts": record.artifacts,
            "resumable_from": resumable,
            "turn_count": len(turns),
            "podcast_url": (
                f"/output/jobs/{job_id}/podcast.mp3"
                if record.artifacts.get("podcast")
                else None
            ),
        }

    @app.get("/research/jobs/{job_id}/script")
    def get_job_script(job_id: str) -> dict[str, Any]:
        """返回脚本与音频状态。"""
        try:
            record = job_service.get_job(job_id)
            turns = job_service.get_script(job_id)
        except JobServiceError as exc:
            raise _job_http_error(exc) from exc
        return {
            "job_id": job_id,
            "podcast_stale": record.podcast_stale,
            "turns": [turn.to_dict() for turn in turns],
        }

    @app.get("/research/jobs/{job_id}/report")
    def get_job_report(job_id: str) -> dict[str, Any]:
        """返回 job 的研究报告 Markdown。"""
        try:
            report = job_service.get_report(job_id)
        except JobServiceError as exc:
            raise _job_http_error(exc) from exc
        return {"job_id": job_id, "report": report}

    @app.patch("/research/jobs/{job_id}/turns/{index}")
    def edit_job_turn(job_id: str, index: int, payload: TurnPatch) -> dict[str, Any]:
        """修改单句台词。"""
        try:
            result = job_service.edit_turn(job_id, index, payload.model_dump(exclude_unset=True))
        except JobServiceError as exc:
            raise _job_http_error(exc) from exc
        return {"job_id": job_id, **result}

    @app.post("/research/jobs/{job_id}/turns/{index}/regenerate")
    def regenerate_job_turn(job_id: str, index: int) -> dict[str, Any]:
        """重生成单句音频并重新合成整期。"""
        try:
            result = job_service.regenerate_turn(job_id, index)
        except JobServiceError as exc:
            raise _job_http_error(exc) from exc
        return {"job_id": job_id, **result}

    @app.post("/research/jobs/{job_id}/podcast/resynthesize")
    def resynthesize_job(job_id: str) -> dict[str, Any]:
        """只用现有音频重新合成整期。"""
        try:
            result = job_service.resynthesize(job_id)
        except JobServiceError as exc:
            raise _job_http_error(exc) from exc
        return {"job_id": job_id, **result}

    @app.post("/research/jobs/{job_id}/resume")
    def resume_job(job_id: str, payload: ResumeRequest, request: Request) -> StreamingResponse:
        """从音频或合成阶段续作。"""
        try:
            record = job_service.get_job(job_id)
            config = job_service.config_for_job(record)
            controller = ResumeController()
            generator = job_service.resume_stream(
                job_id,
                payload.from_stage,
                cancel_check=controller.is_cancelled,
            )
            job_service.registry.register(job_id, controller)
        except JobServiceError as exc:
            raise _job_http_error(exc) from exc
        except Exception as exc:
            logger.exception("Failed to resume job %s", job_id)
            raise HTTPException(status_code=500, detail="续作启动失败") from exc
        return _sse_stream(
            generator,
            job_id,
            request,
            config,
            agent=controller,
            topic=record.topic,
        )

    @app.post("/research/jobs/{job_id}/cancel")
    def cancel_job(job_id: str) -> dict[str, str]:
        """按 job 取消。"""
        if job_service.registry.cancel(job_id):
            return {"status": "cancelled", "job_id": job_id}
        try:
            job_service.get_job(job_id)
        except JobServiceError as exc:
            raise _job_http_error(exc) from exc
        return {"status": "no_task", "job_id": job_id}

    @app.post("/research/jobs/{job_id}/outline/continue")
    def continue_job_outline(job_id: str, payload: OutlineContinueRequest) -> dict[str, str]:
        """按 job 确认报告大纲。"""
        runtime = job_service.registry.get(job_id)
        if runtime and not runtime.agent.is_cancelled():
            if runtime.agent.submit_report_outline_action(payload.action):
                return {"status": "accepted", "action": payload.action, "job_id": job_id}
        return {"status": "no_waiting_task", "job_id": job_id}

    @app.post("/research/stream")
    async def stream_research(payload: ResearchRequest, request: Request) -> StreamingResponse:
        """触发流式研究任务。"""
        job = None
        try:
            config = _build_config(payload)
            job = job_service.create_job(payload.topic, config)
            agent = job_service.build_agent(config, job)
            job_service.registry.register(job.job_id, agent)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Failed to start job")
            if job is not None:
                _mark_job(job.job_id, JobStatus.FAILED, str(exc))
            raise HTTPException(status_code=500, detail="任务启动失败") from exc

        return _sse_stream(
            agent.run_stream(payload.topic),
            job.job_id,
            request,
            config,
            agent=agent,
            announce=True,
            topic=payload.topic,
        )

    def _job_http_error(exc: JobServiceError) -> HTTPException:
        return HTTPException(
            status_code=exc.http_status,
            detail={"code": exc.code, "message": str(exc)},
        )

    def _mark_job(job_id: str, status: JobStatus, detail: str | None = None) -> None:
        try:
            record = job_service.store.load(job_id)
            record.status = status
            if detail:
                record.error = {
                    "stage": record.stage.value,
                    "code": status.value.upper(),
                    "message": detail,
                }
            job_service.store.save_job(record)
        except Exception:
            logger.warning("Failed to mark job %s as %s", job_id, status.value)

    def _persist_stage_timings(
        job_id: str,
        marks: dict[str, int],
        total_ms: int,
    ) -> None:
        if not marks and not total_ms:
            return
        try:
            record = job_service.store.load(job_id)
            timings: dict[str, int] = {}
            research_end = marks.get("report")
            report_end = marks.get("script")
            script_end = marks.get("audio")
            audio_end = marks.get("synthesis")
            if research_end is not None:
                timings["research"] = research_end
            if report_end is not None and research_end is not None:
                timings["report"] = report_end - research_end
            if script_end is not None and report_end is not None:
                timings["script"] = script_end - report_end
            if audio_end is not None and script_end is not None:
                timings["audio"] = audio_end - script_end
            if audio_end is not None:
                timings["synthesis"] = total_ms - audio_end
            timings["total"] = total_ms
            record.timings.update(timings)
            job_service.store.save_job(record)
        except Exception:
            logger.warning("Failed to persist timings for job %s", job_id)

    def _sse_event(payload: dict[str, Any]) -> str:
        return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"

    def _sse_stream(
        sync_generator: Any,
        job_id: str,
        request: Request,
        config: Configuration,
        *,
        agent: DeepResearchAgent | None = None,
        announce: bool = False,
        topic: str = "",
    ) -> StreamingResponse:
        async def event_iterator() -> Any:
            loop = asyncio.get_running_loop()
            event_queue: asyncio.Queue = asyncio.Queue()
            sentinel = object()
            stop_flag = {"stop": False}

            def push(event: dict[str, Any]) -> None:
                payload = dict(event)
                payload.setdefault("job_id", job_id)
                loop.call_soon_threadsafe(event_queue.put_nowait, payload)

            def run_generator() -> None:
                try:
                    for event in sync_generator:
                        if stop_flag["stop"]:
                            break
                        if agent is not None and agent.is_cancelled():
                            break
                        push(event)
                except VoxRecError as exc:
                    logger.warning("Business error in generator: %s", exc)
                    push({"type": "error", "detail": str(exc)})
                except JobServiceError as exc:
                    logger.warning("Job service error in generator: %s", exc)
                    push({"type": "error", "detail": str(exc), "code": exc.code})
                except Exception:
                    logger.exception("Unexpected error in generator")
                    push({"type": "error", "detail": "内部错误，请稍后重试"})
                finally:
                    loop.call_soon_threadsafe(event_queue.put_nowait, sentinel)

            async def monitor_disconnect() -> None:
                while True:
                    if await request.is_disconnected():
                        logger.info("Client disconnected detected by monitor")
                        stop_flag["stop"] = True
                        if agent is not None:
                            agent.cancel()
                        return
                    await asyncio.sleep(0.5)

            monitor_task = asyncio.create_task(monitor_disconnect())
            executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
            loop.run_in_executor(executor, run_generator)
            heartbeat_interval = max(config.sse_heartbeat_interval, 5)
            last_heartbeat_at = loop.time()
            started_at = loop.time()
            stage_marks: dict[str, int] = {}

            try:
                if announce:
                    yield _sse_event(
                        {
                            "type": "job_started",
                            "job_id": job_id,
                            "topic": topic,
                            "resumed": False,
                        }
                    )
                while True:
                    try:
                        item = await asyncio.wait_for(event_queue.get(), timeout=1.0)
                    except asyncio.TimeoutError:
                        if agent is not None and agent.is_cancelled():
                            yield _sse_event({"type": "cancelled", "message": "研究任务已被用户取消"})
                            break
                        now = loop.time()
                        if now - started_at >= config.workflow_max_seconds:
                            stop_flag["stop"] = True
                            if agent is not None:
                                agent.cancel()
                            yield _sse_event(
                                {
                                    "type": "error",
                                    "detail": (
                                        f"工作流超过最长运行时间 "
                                        f"{config.workflow_max_seconds} 秒，已自动取消"
                                    ),
                                }
                            )
                            break
                        if now - last_heartbeat_at >= heartbeat_interval:
                            yield _sse_event(
                                {
                                    "type": "heartbeat",
                                    "message": "后端仍在处理，请保持页面打开",
                                }
                            )
                            last_heartbeat_at = now
                        continue

                    if item is sentinel:
                        break

                    yield _sse_event(item)
                    last_heartbeat_at = loop.time()
                    event_type = item.get("type")
                    if event_type == "stage_change":
                        stage_marks[str(item.get("stage"))] = round(
                            (loop.time() - started_at) * 1000
                        )
                    if event_type == "error":
                        _mark_job(job_id, JobStatus.FAILED, str(item.get("detail") or "任务失败"))
                        break
                    if event_type == "cancelled":
                        _mark_job(job_id, JobStatus.CANCELLED, str(item.get("message") or "任务已取消"))
                        break
                    if event_type == "done":
                        break
            finally:
                if agent is not None:
                    agent.cancel()
                monitor_task.cancel()
                try:
                    await monitor_task
                except asyncio.CancelledError:
                    pass
                executor.shutdown(wait=False)
                job_service.registry.unregister(job_id)
                _persist_stage_timings(
                    job_id,
                    stage_marks,
                    round((loop.time() - started_at) * 1000),
                )
                try:
                    record = job_service.store.load(job_id)
                    if record.status in JobStatus.running():
                        _mark_job(job_id, JobStatus.INTERRUPTED, "连接结束，任务未完成")
                except Exception:
                    pass

        return StreamingResponse(
            event_iterator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
        )

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    _config = Configuration.from_env()
    uvicorn.run(
        "main:app",
        host=_config.host,
        port=_config.port,
        reload=True,
        log_level=_config.log_level.lower(),
    )
