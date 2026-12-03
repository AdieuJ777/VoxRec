"""Job 数据模型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any
from uuid import uuid4

SCHEMA_VERSION = 1


class JobStatus(str, Enum):
    """job 生命周期状态。"""

    CREATED = "created"
    RESEARCHING = "researching"
    REPORTING = "reporting"
    SCRIPT_READY = "script_ready"
    AUDIO_GENERATING = "audio_generating"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"

    @classmethod
    def running(cls) -> set[JobStatus]:
        """返回进程运行中的状态集合。"""
        return {cls.CREATED, cls.RESEARCHING, cls.REPORTING, cls.AUDIO_GENERATING}


class JobStage(str, Enum):
    """job 当前阶段。"""

    CREATED = "created"
    RESEARCH = "research"
    REPORT = "report"
    SCRIPT = "script"
    AUDIO = "audio"
    SYNTHESIS = "synthesis"
    DONE = "done"


class TurnStatus(str, Enum):
    """单句音频状态。"""

    PENDING = "pending"
    READY = "ready"
    FAILED = "failed"


def now_iso() -> str:
    """返回带本地时区的 ISO8601 时间。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def new_job_id() -> str:
    """生成 job_id：本地时间 + 4 位随机后缀。"""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{stamp}_{uuid4().hex[:4]}"


@dataclass
class ScriptTurnState:
    """脚本中的一句台词及其音频状态。"""

    index: int
    role: str
    content: str
    emotion: str | None = None
    audio_tag: str | None = None
    audio_file: str | None = None
    duration_ms: int | None = None
    status: TurnStatus = TurnStatus.PENDING
    edited: bool = False
    tts_revision: int = 0
    updated_at: str = field(default_factory=now_iso)

    def to_dict(self) -> dict[str, Any]:
        """转换为可 JSON 序列化的字典。"""
        return {
            "index": self.index,
            "role": self.role,
            "content": self.content,
            "emotion": self.emotion,
            "audio_tag": self.audio_tag,
            "audio_file": self.audio_file,
            "duration_ms": self.duration_ms,
            "status": self.status.value,
            "edited": self.edited,
            "tts_revision": self.tts_revision,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> ScriptTurnState:
        """从字典恢复单句状态。"""
        return cls(
            index=int(payload["index"]),
            role=str(payload["role"]),
            content=str(payload["content"]),
            emotion=payload.get("emotion"),
            audio_tag=payload.get("audio_tag"),
            audio_file=payload.get("audio_file"),
            duration_ms=payload.get("duration_ms"),
            status=TurnStatus(payload.get("status", TurnStatus.PENDING.value)),
            edited=bool(payload.get("edited", False)),
            tts_revision=int(payload.get("tts_revision", 0)),
            updated_at=str(payload.get("updated_at") or now_iso()),
        )


@dataclass
class JobRecord:
    """job.json 的内存表示。"""

    job_id: str
    topic: str
    created_at: str = field(default_factory=now_iso)
    updated_at: str = field(default_factory=now_iso)
    status: JobStatus = JobStatus.CREATED
    stage: JobStage = JobStage.CREATED
    source: str = "stream"
    config_snapshot: dict[str, Any] = field(default_factory=dict)
    timings: dict[str, int] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    artifacts: dict[str, Any] = field(default_factory=dict)
    podcast_stale: bool = False
    error: dict[str, Any] | None = None
    note_id: str | None = None
    schema_version: int = SCHEMA_VERSION

    def touch(self) -> None:
        """更新修改时间。"""
        self.updated_at = now_iso()

    def to_dict(self) -> dict[str, Any]:
        """转换为可 JSON 序列化的字典。"""
        return {
            "schema_version": self.schema_version,
            "job_id": self.job_id,
            "topic": self.topic,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "status": self.status.value,
            "stage": self.stage.value,
            "source": self.source,
            "config_snapshot": self.config_snapshot,
            "timings": self.timings,
            "counts": self.counts,
            "artifacts": self.artifacts,
            "podcast_stale": self.podcast_stale,
            "error": self.error,
            "note_id": self.note_id,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> JobRecord:
        """从字典恢复 job。"""
        version = int(payload.get("schema_version", SCHEMA_VERSION))
        if version > SCHEMA_VERSION:
            raise ValueError(f"unsupported job schema version: {version}")
        return cls(
            job_id=str(payload["job_id"]),
            topic=str(payload["topic"]),
            created_at=str(payload.get("created_at") or now_iso()),
            updated_at=str(payload.get("updated_at") or now_iso()),
            status=JobStatus(payload.get("status", JobStatus.CREATED.value)),
            stage=JobStage(payload.get("stage", JobStage.CREATED.value)),
            source=str(payload.get("source", "stream")),
            config_snapshot=dict(payload.get("config_snapshot") or {}),
            timings=dict(payload.get("timings") or {}),
            counts=dict(payload.get("counts") or {}),
            artifacts=dict(payload.get("artifacts") or {}),
            podcast_stale=bool(payload.get("podcast_stale", False)),
            error=payload.get("error"),
            note_id=payload.get("note_id"),
            schema_version=version,
        )


EDITABLE_STATUSES = frozenset(
    {
        JobStatus.SCRIPT_READY,
        JobStatus.DONE,
        JobStatus.FAILED,
        JobStatus.CANCELLED,
        JobStatus.INTERRUPTED,
    }
)


def build_turn_states(script: list[dict[str, Any]]) -> list[ScriptTurnState]:
    """把脚本 JSON 转为带音频元信息的 turn 列表。"""
    turns: list[ScriptTurnState] = []
    for index, item in enumerate(script):
        role = str(item.get("role", "")).strip()
        content = str(item.get("content", "")).strip()
        turns.append(
            ScriptTurnState(
                index=index,
                role=role,
                content=content,
                emotion=(str(item["emotion"]).strip() if item.get("emotion") else None),
                audio_tag=(str(item["audio_tag"]).strip() if item.get("audio_tag") else None),
            )
        )
    return turns
