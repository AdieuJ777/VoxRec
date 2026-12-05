"""端到端冒烟测试：走 job + 流式入口跑完整工作流。"""

# ruff: noqa: E402, I001

import sys
from pathlib import Path

project_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(project_root / "src"))

from dotenv import load_dotenv

env_path = project_root / ".env"
if env_path.exists():
    print(f"Loading environment from {env_path}")
    load_dotenv(env_path)
else:
    print(f"Warning: .env file not found at {env_path}")

import logging

from config import Configuration, SearchAPI
from jobs.service import JobService


def configure_logging() -> None:
    """保留关键日志，压掉第三方与高频模块噪音。"""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    for logger_name in [
        "services.planner",
        "services.search",
        "services.audio_generator",
        "services.audio_synthesizer",
        "services.script_generator",
        "httpx",
        "httpcore",
        "urllib3",
    ]:
        logging.getLogger(logger_name).setLevel(logging.WARNING)


def main() -> int:
    configure_logging()
    config = Configuration.from_env()
    config.max_web_research_loops = 1
    config.search_api = SearchAPI.TAVILY

    print("\nCurrent Configuration:")
    print(f"Model: {config.active_llm_model()}")
    print(f"Search API: {config.search_api}")
    print(f"TTS Enabled: {bool(config.tts_api_key)}")
    print(f"FFmpeg Path: {config.ffmpeg_path}")

    topic = "DeepSeek Technical Report"
    service = JobService()
    job = service.create_job(topic, config)
    agent = service.build_agent(config, job)
    print(f"Starting research on topic: {topic} (job {job.job_id})")

    report = ""
    script_turns = 0
    podcast_file: str | None = None
    error: str | None = None

    try:
        for event in agent.run_stream(topic):
            event_type = event.get("type")
            if event_type == "final_report":
                report = str(event.get("report") or "")
            elif event_type == "podcast_script":
                script_turns = int(event.get("turns") or 0)
            elif event_type == "podcast_ready":
                podcast_file = event.get("file")
            elif event_type == "error":
                error = str(event.get("detail"))
    except Exception as exc:  # noqa: BLE001 - 冒烟脚本需要打印完整失败原因
        error = str(exc)

    print("\n" + "=" * 50)
    if error:
        print(f"WORKFLOW FAILED: {error}")
        return 1
    print("WORKFLOW COMPLETED SUCCESSFULLY")
    print("=" * 50)
    print(f"Report Length: {len(report)}")
    print(f"Podcast Script Turns: {script_turns}")
    print(f"Podcast File: {podcast_file}")
    print(f"Job Directory: {service.store.job_dir(job.job_id)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
