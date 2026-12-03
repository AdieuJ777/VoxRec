"""运行中的 job 注册表。"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class JobRuntime:
    """一个正在运行的 job 及其 agent。"""

    job_id: str
    agent: Any
    started_at: float = field(default_factory=time.monotonic)


class JobRegistry:
    """按 job_id 管理运行中的 agent 和操作锁。"""

    def __init__(self) -> None:
        """初始化注册表。"""
        self._lock = threading.Lock()
        self._jobs: dict[str, JobRuntime] = {}
        self._operation_locks: dict[str, threading.Lock] = {}

    def register(self, job_id: str, agent: Any) -> JobRuntime:
        """注册运行中的 job。"""
        runtime = JobRuntime(job_id=job_id, agent=agent)
        with self._lock:
            self._jobs[job_id] = runtime
            self._operation_locks.setdefault(job_id, threading.Lock())
        logger.info("Job registered: %s", job_id)
        return runtime

    def get(self, job_id: str) -> JobRuntime | None:
        """按 job_id 获取运行时。"""
        with self._lock:
            return self._jobs.get(job_id)

    def unregister(self, job_id: str) -> None:
        """移除已结束的 job。"""
        with self._lock:
            self._jobs.pop(job_id, None)
        logger.info("Job unregistered: %s", job_id)

    def is_running(self, job_id: str) -> bool:
        """判断 job 是否仍在运行。"""
        with self._lock:
            return job_id in self._jobs

    def latest_job_id(self) -> str | None:
        """返回最近注册的 job_id。"""
        with self._lock:
            if not self._jobs:
                return None
            return max(self._jobs.values(), key=lambda item: item.started_at).job_id

    def cancel(self, job_id: str) -> bool:
        """请求取消指定 job。"""
        runtime = self.get(job_id)
        if runtime is None:
            return False
        runtime.agent.cancel()
        return True

    def operation_lock(self, job_id: str) -> threading.Lock:
        """返回 job 级操作锁（编辑、重生成、续作互斥）。"""
        with self._lock:
            return self._operation_locks.setdefault(job_id, threading.Lock())
