"""Job 文件系统持久化。"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from jobs.models import (
    SCHEMA_VERSION,
    JobRecord,
    JobStage,
    JobStatus,
    ScriptTurnState,
    now_iso,
)

logger = logging.getLogger(__name__)

JOB_ID_PATTERN = re.compile(r"^\d{8}_\d{6}_[a-z0-9]{4}$")
JSON_NAME_PATTERN = re.compile(r"^[a-z0-9_]+\.json$")
TEXT_NAME_PATTERN = re.compile(r"^[a-z0-9_]+\.md$")
DEFAULT_BASE_DIR = Path(__file__).resolve().parents[2] / "output" / "jobs"


class JobStoreError(Exception):
    """Job 持久化异常。"""


class JobStore:
    """管理 output/jobs/{job_id}/ 下的读写与恢复。"""

    def __init__(self, base_dir: str | Path | None = None) -> None:
        """初始化存储根目录。"""
        self.base_dir = Path(base_dir) if base_dir else DEFAULT_BASE_DIR
        self.base_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # 创建与读取
    # ------------------------------------------------------------------
    def create(
        self,
        topic: str,
        config_snapshot: dict[str, Any] | None = None,
        *,
        source: str = "stream",
    ) -> JobRecord:
        """创建新 job 目录与初始 job.json。"""
        job_dir = self._reserve_job_dir()
        (job_dir / "audio").mkdir()
        record = JobRecord(
            job_id=job_dir.name,
            topic=topic,
            source=source,
            config_snapshot=dict(config_snapshot or {}),
        )
        self.save_job(record)
        return record

    def _reserve_job_dir(self) -> Path:
        """生成不冲突的 job 目录。"""
        for _ in range(5):
            job_id = self._new_job_id()
            job_dir = self.base_dir / job_id
            try:
                job_dir.mkdir(parents=False, exist_ok=False)
            except FileExistsError:
                continue
            return job_dir
        raise JobStoreError("failed to allocate unique job directory")

    @staticmethod
    def _new_job_id() -> str:
        from jobs.models import new_job_id

        return new_job_id()

    def load(self, job_id: str) -> JobRecord:
        """读取并校验 job.json。"""
        path = self.job_dir(job_id) / "job.json"
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise JobStoreError(f"job not found: {job_id}") from exc
        except json.JSONDecodeError as exc:
            raise JobStoreError(f"job.json is not valid JSON: {job_id}") from exc
        try:
            return JobRecord.from_dict(payload)
        except (KeyError, TypeError, ValueError) as exc:
            raise JobStoreError(f"job.json is invalid: {job_id}") from exc

    def save_job(self, record: JobRecord) -> None:
        """原子写入 job.json。"""
        record.touch()
        path = self.job_dir(record.job_id) / "job.json"
        _atomic_write_json(path, record.to_dict())

    def update(self, job_id: str, **fields: Any) -> JobRecord:
        """更新 job 字段并写回。"""
        record = self.load(job_id)
        for key, value in fields.items():
            if not hasattr(record, key):
                raise JobStoreError(f"unknown job field: {key}")
            setattr(record, key, value)
        self.save_job(record)
        return record

    def set_status(
        self,
        job_id: str,
        status: JobStatus,
        *,
        stage: JobStage | None = None,
        error: dict[str, Any] | None = None,
    ) -> JobRecord:
        """更新状态、阶段和错误信息。"""
        fields: dict[str, Any] = {"status": status}
        if stage is not None:
            fields["stage"] = stage
        if error is not None:
            fields["error"] = error
        return self.update(job_id, **fields)

    def list_jobs(self, limit: int | None = 10) -> list[JobRecord]:
        """列出可读取的 job，按更新时间倒序。"""
        jobs: list[JobRecord] = []
        for job_file in self.base_dir.glob("*/job.json"):
            try:
                jobs.append(self.load(job_file.parent.name))
            except (JobStoreError, OSError, ValueError):
                logger.warning("Skipping unreadable job: %s", job_file.parent.name)
        jobs.sort(key=lambda item: item.updated_at, reverse=True)
        return jobs if limit is None else jobs[:limit]

    def recover(self) -> list[JobRecord]:
        """将运行中的 job 标记为 interrupted。"""
        jobs = self.list_jobs(limit=None)
        for record in jobs:
            if record.status in JobStatus.running():
                record.status = JobStatus.INTERRUPTED
                self.save_job(record)
        return jobs

    # ------------------------------------------------------------------
    # 产物读写
    # ------------------------------------------------------------------
    def save_json(self, job_id: str, filename: str, payload: Any) -> None:
        """写入 job 目录下的 JSON 产物。"""
        if not JSON_NAME_PATTERN.fullmatch(filename):
            raise JobStoreError(f"invalid json filename: {filename}")
        _atomic_write_json(self.job_dir(job_id) / filename, payload)

    def load_json(self, job_id: str, filename: str) -> Any:
        """读取 job 目录下的 JSON 产物。"""
        if not JSON_NAME_PATTERN.fullmatch(filename):
            raise JobStoreError(f"invalid json filename: {filename}")
        path = self.job_dir(job_id) / filename
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise JobStoreError(f"artifact not found: {filename}") from exc
        except json.JSONDecodeError as exc:
            raise JobStoreError(f"artifact is not valid JSON: {filename}") from exc

    def save_text(self, job_id: str, filename: str, text: str) -> None:
        """写入 job 目录下的 Markdown 产物。"""
        if not TEXT_NAME_PATTERN.fullmatch(filename):
            raise JobStoreError(f"invalid text filename: {filename}")
        _atomic_write_text(self.job_dir(job_id) / filename, text)

    def load_text(self, job_id: str, filename: str) -> str:
        """读取 job 目录下的 Markdown 产物。"""
        if not TEXT_NAME_PATTERN.fullmatch(filename):
            raise JobStoreError(f"invalid text filename: {filename}")
        path = self.job_dir(job_id) / filename
        try:
            return path.read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise JobStoreError(f"artifact not found: {filename}") from exc

    def save_script(self, job_id: str, turns: list[ScriptTurnState]) -> None:
        """原子写入 script.json。"""
        payload = {
            "schema_version": SCHEMA_VERSION,
            "updated_at": now_iso(),
            "turns": [turn.to_dict() for turn in turns],
        }
        _atomic_write_json(self.job_dir(job_id) / "script.json", payload)

    def load_script(self, job_id: str) -> list[ScriptTurnState]:
        """读取 script.json；不存在时返回空列表。"""
        path = self.job_dir(job_id) / "script.json"
        if not path.exists():
            return []
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            return [ScriptTurnState.from_dict(item) for item in payload.get("turns", [])]
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise JobStoreError(f"script.json is invalid: {job_id}") from exc

    # ------------------------------------------------------------------
    # 路径
    # ------------------------------------------------------------------
    def job_dir(self, job_id: str) -> Path:
        """返回校验后的 job 目录。"""
        if not isinstance(job_id, str) or not JOB_ID_PATTERN.fullmatch(job_id):
            raise JobStoreError(f"invalid job_id: {job_id!r}")
        root = self.base_dir.resolve()
        path = (root / job_id).resolve()
        if path.parent != root:
            raise JobStoreError(f"job path escapes base dir: {job_id}")
        return path

    def audio_dir(self, job_id: str) -> Path:
        """返回并确保音频目录存在。"""
        path = self.job_dir(job_id) / "audio"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def podcast_path(self, job_id: str) -> Path:
        """返回最终播客文件路径。"""
        return self.job_dir(job_id) / "podcast.mp3"

    def resolve_artifact(self, job_id: str, relative: str) -> Path:
        """解析 job 内相对路径，拒绝越界。"""
        base = self.job_dir(job_id).resolve()
        path = (base / relative).resolve()
        if path != base and base not in path.parents:
            raise JobStoreError(f"artifact path escapes job dir: {relative}")
        return path


def _atomic_write_text(path: Path, text: str) -> None:
    """写临时文件后原子替换。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _atomic_write_json(path: Path, payload: Any) -> None:
    """以 UTF-8 JSON 原子写入。"""
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    _atomic_write_text(path, text)
