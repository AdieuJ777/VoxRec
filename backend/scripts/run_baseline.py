"""运行单主题基线并记录耗时、调用次数与搜索快照。"""

# ruff: noqa: E402, I001

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from dotenv import load_dotenv

load_dotenv(PROJECT_ROOT / ".env")

import agents.researcher as researcher_module
import services.llm as llm_module
from config import Configuration
from jobs.service import JobService
from services.audio_generator import AudioGenerationService
from services.audio_synthesizer import PodcastSynthesisService

TOPICS = {
    "A1": "AI Agent 的发展趋势",
    "A2": "固态电池产业化进展",
}


class Counters:
    """线程安全地记录 LLM、TTS 与合成调用。"""

    def __init__(self) -> None:
        """初始化计数器。"""
        self._lock = threading.Lock()
        self.llm_calls: list[dict[str, Any]] = []
        self.tts_calls: list[dict[str, Any]] = []
        self.synth_calls: list[dict[str, Any]] = []

    def add_llm(
        self,
        kind: str,
        model: str,
        input_chars: int,
        output_chars: int,
        started: float,
        error: str | None = None,
    ) -> None:
        """记录一次 LLM 调用。"""
        with self._lock:
            self.llm_calls.append(
                {
                    "kind": kind,
                    "model": model,
                    "input_chars": input_chars,
                    "output_chars": output_chars,
                    "duration_ms": round((time.monotonic() - started) * 1000),
                    "error": error,
                }
            )

    def add_tts(self, chars: int, started: float, error: str | None = None) -> None:
        """记录一次 TTS 调用。"""
        with self._lock:
            self.tts_calls.append(
                {
                    "chars": chars,
                    "duration_ms": round((time.monotonic() - started) * 1000),
                    "error": error,
                }
            )

    def add_synth(self, started: float, error: str | None = None) -> None:
        """记录一次合成调用。"""
        with self._lock:
            self.synth_calls.append(
                {
                    "duration_ms": round((time.monotonic() - started) * 1000),
                    "error": error,
                }
            )


def _call_args(args: tuple[Any, ...], kwargs: dict[str, Any]) -> tuple[str, str, str]:
    """从位置参数或关键字参数中提取 prompt 与模型。"""
    system_prompt = kwargs.get("system_prompt") or (args[1] if len(args) > 1 else "")
    user_prompt = kwargs.get("user_prompt") or (args[2] if len(args) > 2 else "")
    model = kwargs.get("model") or (args[3] if len(args) > 3 else "")
    return str(system_prompt), str(user_prompt), str(model)


def _output_size(value: Any) -> int:
    """估算输出字符数。"""
    if isinstance(value, str):
        return len(value)
    return len(json.dumps(value, ensure_ascii=False))


def install_llm_counters(counters: Counters) -> None:
    """包装 LLM 调用函数，记录调用次数与字符数。"""
    original_text = llm_module.call_llm
    original_json = llm_module.call_llm_json
    original_stream = llm_module.stream_llm

    def call_llm(*args: Any, **kwargs: Any) -> Any:
        system_prompt, user_prompt, model = _call_args(args, kwargs)
        started = time.monotonic()
        try:
            result = original_text(*args, **kwargs)
        except Exception as exc:
            counters.add_llm("text", model, len(system_prompt) + len(user_prompt), 0, started, str(exc))
            raise
        counters.add_llm(
            "text", model, len(system_prompt) + len(user_prompt), _output_size(result), started
        )
        return result

    def call_llm_json(*args: Any, **kwargs: Any) -> Any:
        system_prompt, user_prompt, model = _call_args(args, kwargs)
        started = time.monotonic()
        try:
            result = original_json(*args, **kwargs)
        except Exception as exc:
            counters.add_llm("json", model, len(system_prompt) + len(user_prompt), 0, started, str(exc))
            raise
        counters.add_llm(
            "json", model, len(system_prompt) + len(user_prompt), _output_size(result), started
        )
        return result

    def stream_llm(*args: Any, **kwargs: Any) -> Any:
        system_prompt, user_prompt, model = _call_args(args, kwargs)
        started = time.monotonic()
        output_chars = 0
        try:
            generator = original_stream(*args, **kwargs)
        except Exception as exc:
            counters.add_llm("stream", model, len(system_prompt) + len(user_prompt), 0, started, str(exc))
            raise

        def iterator() -> Any:
            nonlocal output_chars
            try:
                for chunk in generator:
                    output_chars += len(chunk)
                    yield chunk
            except Exception as exc:
                counters.add_llm(
                    "stream",
                    model,
                    len(system_prompt) + len(user_prompt),
                    output_chars,
                    started,
                    str(exc),
                )
                raise
            counters.add_llm(
                "stream", model, len(system_prompt) + len(user_prompt), output_chars, started
            )

        return iterator()

    llm_module.call_llm = call_llm
    llm_module.call_llm_json = call_llm_json
    llm_module.stream_llm = stream_llm


def install_audio_counters(counters: Counters) -> None:
    """包装 TTS 与合成方法，记录调用次数和耗时。"""
    original_tts = AudioGenerationService._call_tts_api

    def call_tts(self: Any, content: str, *args: Any, **kwargs: Any) -> Any:
        started = time.monotonic()
        try:
            result = original_tts(self, content, *args, **kwargs)
        except Exception as exc:
            counters.add_tts(len(content), started, str(exc))
            raise
        counters.add_tts(len(content), started)
        return result

    original_synth = PodcastSynthesisService.synthesize_podcast

    def synthesize(self: Any, *args: Any, **kwargs: Any) -> Any:
        started = time.monotonic()
        try:
            result = original_synth(self, *args, **kwargs)
        except Exception as exc:
            counters.add_synth(started, str(exc))
            raise
        counters.add_synth(started)
        return result

    AudioGenerationService._call_tts_api = call_tts
    PodcastSynthesisService.synthesize_podcast = synthesize


def install_snapshot_recorder(topic_id: str, snapshot_root: Path) -> None:
    """包装搜索调度，保存每个查询的原始结果。"""
    original_dispatch = researcher_module.dispatch_search

    def dispatch(query: str, config: Configuration) -> Any:
        payload, notices, backend = original_dispatch(query, config)
        target_dir = snapshot_root / topic_id
        target_dir.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha1(query.encode("utf-8")).hexdigest()[:16]
        path = target_dir / f"{digest}.json"
        if not path.exists():
            path.write_text(
                json.dumps(
                    {
                        "topic_id": topic_id,
                        "query": query,
                        "captured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                        "backend": backend,
                        "notices": notices,
                        "payload": payload,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        return payload, notices, backend

    researcher_module.dispatch_search = dispatch


def _stage_timings(marks: dict[str, float], total_ms: float | None) -> dict[str, int | None]:
    """根据阶段时间戳计算各阶段耗时。"""
    order = ["report", "script", "audio", "synthesis"]
    starts = {"research": 0.0}
    for previous, current in zip(["research", *order[:-1]], order):
        if current in marks:
            starts[current] = marks[current]
    ends = {
        "research": marks.get("report"),
        "report": marks.get("script"),
        "script": marks.get("audio"),
        "audio": marks.get("synthesis"),
        "synthesis": total_ms,
    }
    timings: dict[str, int | None] = {}
    for stage, start in starts.items():
        end = ends.get(stage)
        timings[stage] = None if end is None else round(end - start)
    return timings


def main() -> int:
    """运行基线。"""
    parser = argparse.ArgumentParser(description="Run a VoxRec baseline for one topic.")
    parser.add_argument("--topic-id", default="A1", choices=sorted(TOPICS))
    parser.add_argument("--topic", default=None, help="覆盖评测集主题")
    parser.add_argument("--mode", default="quick", choices=["quick", "deep"])
    args = parser.parse_args()

    topic = args.topic or TOPICS[args.topic_id]
    overrides = Configuration.apply_production_preset(
        search_depth=args.mode,
        podcast_duration="standard",
        podcast_style="plain",
    )
    # 基线不等待人工确认大纲
    overrides["require_report_outline_confirmation"] = False
    config = Configuration.from_env(overrides)

    run_id = f"{time.strftime('%Y%m%d_%H%M%S')}_{args.topic_id}_{args.mode}"
    output_dir = PROJECT_ROOT / "output" / "eval" / "baseline" / run_id
    output_dir.mkdir(parents=True, exist_ok=True)
    snapshot_root = PROJECT_ROOT / "output" / "eval" / "snapshots"

    counters = Counters()
    install_llm_counters(counters)
    install_audio_counters(counters)
    install_snapshot_recorder(args.topic_id, snapshot_root)

    job_service = JobService()
    job = job_service.create_job(topic, config)
    agent = job_service.build_agent(config, job)
    started_at = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    start = time.monotonic()
    marks: dict[str, float] = {}
    ttfa_ms: float | None = None
    total_ms: float | None = None
    error: dict[str, Any] | None = None
    report = ""
    script: Any = None
    podcast_file: str | None = None
    counts = {
        "search_queries": 0,
        "tasks_completed": 0,
        "audio_segments": 0,
        "refine_rounds": 0,
        "source_results": 0,
    }

    events_path = output_dir / "events.jsonl"
    with events_path.open("w", encoding="utf-8") as event_file:
        try:
            for event in agent.run_stream(topic):
                elapsed = (time.monotonic() - start) * 1000
                event_file.write(
                    json.dumps({"t_ms": round(elapsed), **event}, ensure_ascii=False) + "\n"
                )
                event_type = event.get("type")
                if event_type == "stage_change":
                    marks[str(event.get("stage"))] = elapsed
                elif event_type == "audio_progress":
                    counts["audio_segments"] += 1
                    if ttfa_ms is None:
                        ttfa_ms = elapsed
                elif event_type == "podcast_ready":
                    podcast_file = event.get("file")
                    total_ms = elapsed
                elif event_type == "final_report":
                    report = str(event.get("report") or "")
                elif event_type == "podcast_script":
                    script = event.get("script")
                elif event_type == "search_query":
                    counts["search_queries"] += 1
                elif event_type == "sources":
                    counts["source_results"] += int(event.get("result_count") or 0)
                elif event_type == "task_status" and event.get("status") == "completed":
                    counts["tasks_completed"] += 1
                elif event_type == "refine_round":
                    counts["refine_rounds"] += 1
                elif event_type == "error":
                    error = {"stage": "workflow", "code": "WORKFLOW_ERROR", "message": event.get("detail")}
                elif event_type == "cancelled":
                    error = {"stage": "workflow", "code": "CANCELLED", "message": event.get("message")}
        except Exception as exc:
            error = {"stage": "exception", "code": exc.__class__.__name__, "message": str(exc)}
        finally:
            if total_ms is None:
                total_ms = (time.monotonic() - start) * 1000
            if not error and not podcast_file:
                error = {"stage": "synthesis", "code": "NO_PODCAST", "message": "podcast file not produced"}

    (output_dir / "report.md").write_text(report, encoding="utf-8")
    (output_dir / "script.json").write_text(
        json.dumps(script or [], ensure_ascii=False, indent=2), encoding="utf-8"
    )

    result = {
        "run_id": run_id,
        "job_id": job.job_id,
        "topic_id": args.topic_id,
        "topic": topic,
        "config_id": f"baseline-{args.mode}",
        "mode": args.mode,
        "started_at": started_at,
        "status": "failed" if error else "done",
        "error": error,
        "ttfa_ms": ttfa_ms,
        "total_ms": round(total_ms) if total_ms is not None else None,
        "stage_ms": _stage_timings(marks, total_ms),
        "counts": counts,
        "llm_calls": len(counters.llm_calls),
        "llm_input_chars": sum(item["input_chars"] for item in counters.llm_calls),
        "llm_output_chars": sum(item["output_chars"] for item in counters.llm_calls),
        "tts_calls": len(counters.tts_calls),
        "tts_chars": sum(item["chars"] for item in counters.tts_calls),
        "synthesis_calls": len(counters.synth_calls),
        "podcast_file": podcast_file,
        "config_snapshot": {
            "model": config.active_llm_model(),
            "reasoning_effort": config.llm_reasoning_effort,
            "search_api": config.search_api.value,
            "podcast_style": config.podcast_style,
            "podcast_script_target_turns": config.podcast_script_target_turns,
            "max_research_refine_rounds": config.max_research_refine_rounds,
            "max_report_refine_rounds": config.max_report_refine_rounds,
            "enable_report_outline": config.enable_report_outline,
            "enable_script_blueprint": config.enable_script_blueprint,
            "enable_intro_bgm": config.enable_intro_bgm,
        },
        "llm_call_details": counters.llm_calls,
        "tts_call_details": counters.tts_calls,
    }
    timings = {key: value for key, value in result["stage_ms"].items() if value is not None}
    if result["total_ms"] is not None:
        timings["total"] = result["total_ms"]
    counts_for_job = dict(counts)
    counts_for_job["turns"] = len(script or [])
    counts_for_job["tts_calls"] = result["tts_calls"]
    try:
        job_service.store.update(job.job_id, timings=timings, counts=counts_for_job)
    except Exception:
        pass

    (output_dir / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(f"run_id: {run_id}")
    print(f"job_id: {job.job_id}")
    print(f"status: {result['status']}")
    print(f"ttfa_ms: {result['ttfa_ms']}")
    print(f"total_ms: {result['total_ms']}")
    print(f"llm_calls: {result['llm_calls']} tts_calls: {result['tts_calls']}")
    print(f"output: {output_dir}")
    return 0 if not error else 1


if __name__ == "__main__":
    raise SystemExit(main())
