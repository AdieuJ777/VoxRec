"""离线验证 JobStore 的创建、读写、恢复与路径校验。"""

import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from jobs import (  # noqa: E402
    JobStage,
    JobStatus,
    JobStore,
    JobStoreError,
    ScriptTurnState,
    TurnStatus,
)


def main() -> int:
    """运行验证用例。"""
    with tempfile.TemporaryDirectory(prefix="voxrec_job_store_") as tmp:
        store = JobStore(Path(tmp))

        record = store.create("测试主题", {"search_depth": "quick"})
        assert record.job_id, "job_id should not be empty"
        assert store.load(record.job_id).topic == "测试主题"

        turns = [
            ScriptTurnState(
                index=0,
                role="Host",
                content="你好，欢迎收听。",
                status=TurnStatus.READY,
                audio_file="audio/000_Host.wav",
                duration_ms=1200,
            )
        ]
        store.save_script(record.job_id, turns)
        loaded_turns = store.load_script(record.job_id)
        assert len(loaded_turns) == 1
        assert loaded_turns[0].audio_file == "audio/000_Host.wav"
        assert loaded_turns[0].status == TurnStatus.READY

        store.save_json(record.job_id, "plan.json", {"tasks": []})
        assert store.load_json(record.job_id, "plan.json")["tasks"] == []
        store.save_text(record.job_id, "report.md", "# 报告")

        store.update(
            record.job_id,
            status=JobStatus.AUDIO_GENERATING,
            stage=JobStage.AUDIO,
        )
        store.recover()
        assert store.load(record.job_id).status == JobStatus.INTERRUPTED

        corrupt_dir = store.base_dir / "20260101_000000_dead"
        corrupt_dir.mkdir()
        (corrupt_dir / "job.json").write_text("{not json", encoding="utf-8")
        readable = store.list_jobs(limit=None)
        assert all(job.job_id != corrupt_dir.name for job in readable)

        for bad_id in ("../escape", "20260101_000000_dead/../x", "bad"):
            try:
                store.load(bad_id)
            except JobStoreError:
                pass
            else:
                raise AssertionError(f"invalid job_id accepted: {bad_id}")

        try:
            store.resolve_artifact(record.job_id, "../../escape.txt")
        except JobStoreError:
            pass
        else:
            raise AssertionError("artifact path escape accepted")

        assert not list(store.base_dir.rglob("*.tmp")), "temporary files should be cleaned"

    print("PASS: job store")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
