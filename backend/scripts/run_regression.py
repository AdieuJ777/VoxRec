"""对指定 job 做编辑与续作回归，复制 job 避免破坏基线。"""

# ruff: noqa: E402, I001

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from dotenv import load_dotenv

load_dotenv(PROJECT_ROOT / ".env")

from jobs import JobStatus, TurnStatus  # noqa: E402
from jobs.service import JobService  # noqa: E402


def _hash(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()


def _media_duration_ms(path: Path, ffmpeg_path: str | None) -> int:
    """用 ffprobe 读取 wav/mp3 时长。"""
    ffprobe = "ffprobe"
    if ffmpeg_path:
        candidate = Path(ffmpeg_path).with_name("ffprobe.exe")
        if candidate.exists():
            ffprobe = str(candidate)
        elif Path(ffmpeg_path).with_name("ffprobe").exists():
            ffprobe = str(Path(ffmpeg_path).with_name("ffprobe"))
    output = subprocess.check_output(
        [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        text=True,
    )
    return round(float(output.strip()) * 1000)


def _copy_job(service: JobService, source_id: str, suffix: str) -> str:
    """复制 job 产物到新 job，返回新 job_id。"""
    store = service.store
    source = store.load(source_id)
    config = service.config_for_job(source)
    new = store.create(f"{source.topic} [{suffix}]", JobService.config_snapshot(config), source="regression")
    shutil.copytree(
        store.job_dir(source_id),
        store.job_dir(new.job_id),
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns("job.json", "*.tmp"),
    )
    new.status = source.status
    new.stage = source.stage
    new.artifacts = dict(source.artifacts)
    new.counts = dict(source.counts)
    new.timings = dict(source.timings)
    new.podcast_stale = source.podcast_stale
    new.error = source.error
    store.save_job(new)
    return new.job_id


def _run_edit(service: JobService, source_id: str) -> dict[str, Any]:
    job_id = _copy_job(service, source_id, "edit")
    store = service.store
    turns = store.load_script(job_id)
    index = min(5, len(turns) - 1)
    before_hashes = {p.name: _hash(p) for p in sorted(store.audio_dir(job_id).glob("*.wav"))}
    podcast_before = _media_duration_ms(store.podcast_path(job_id), service.config_for_job(store.load(job_id)).ffmpeg_path)
    old_turn_ms = turns[index].duration_ms

    content = f"{turns[index].content}（回归测试修订）"
    service.edit_turn(job_id, index, {"content": content})
    started = time.monotonic()
    result = service.regenerate_turn(job_id, index)
    elapsed = round((time.monotonic() - started) * 1000)

    turns_after = store.load_script(job_id)
    after_hashes = {p.name: _hash(p) for p in sorted(store.audio_dir(job_id).glob("*.wav"))}
    changed = sorted(name for name, digest in after_hashes.items() if before_hashes.get(name) != digest)
    podcast_after = _media_duration_ms(store.podcast_path(job_id), service.config_for_job(store.load(job_id)).ffmpeg_path)
    new_turn_ms = turns_after[index].duration_ms

    return {
        "job_id": job_id,
        "turn_index": index,
        "old_duration_ms": old_turn_ms,
        "new_duration_ms": new_turn_ms,
        "changed_wavs": changed,
        "regenerate_elapsed_ms": elapsed,
        "tts_ms": result.get("tts_ms"),
        "synthesis_ms": result.get("synthesis_ms"),
        "old_podcast_ms": podcast_before,
        "new_podcast_ms": podcast_after,
        "podcast_delta_ms": podcast_after - podcast_before,
        "expected_delta_ms": (new_turn_ms or 0) - (old_turn_ms or 0),
    }


def _run_resume(service: JobService, source_id: str, stage: str) -> dict[str, Any]:
    job_id = _copy_job(service, source_id, f"resume-{stage}")
    store = service.store
    if stage == "audio":
        turns = store.load_script(job_id)
        target = turns[0]
        if target.audio_file:
            store.resolve_artifact(job_id, target.audio_file).unlink(missing_ok=True)
        target.audio_file = None
        target.status = TurnStatus.PENDING
        store.save_script(job_id, turns)
    else:
        store.podcast_path(job_id).unlink(missing_ok=True)
        job = store.load(job_id)
        job.status = JobStatus.DONE
        job.artifacts.pop("podcast", None)
        store.save_job(job)

    started = time.monotonic()
    events = list(service.resume_stream(job_id, stage))
    elapsed = round((time.monotonic() - started) * 1000)
    types = [event.get("type") for event in events]
    return {
        "job_id": job_id,
        "elapsed_ms": elapsed,
        "events": types,
        "podcast_exists": store.podcast_path(job_id).exists(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run edit/resume regression on a completed job.")
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--output", default=None)
    args = parser.parse_args()

    service = JobService()
    source = service.get_job(args.job_id)
    if source.status is not JobStatus.DONE:
        raise SystemExit(f"job must be done, got {source.status.value}")

    result = {
        "source_job_id": args.job_id,
        "source_timings": source.timings,
        "source_counts": source.counts,
        "edit": _run_edit(service, args.job_id),
        "audio_resume": _run_resume(service, args.job_id, "audio"),
        "synthesis_resume": _run_resume(service, args.job_id, "synthesis"),
    }
    output = Path(args.output) if args.output else (
        PROJECT_ROOT / "output" / "eval" / "baseline" / f"regression_{args.job_id}.json"
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(f"output: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
