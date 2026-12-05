"""流水线阶段实现，`agent.py` 只保留编排。"""

from pipeline.audio import AudioPhaseMixin
from pipeline.job_hooks import JobHooksMixin
from pipeline.notes import NotesMixin
from pipeline.report import ReportPhaseMixin
from pipeline.research import ResearchPhaseMixin
from pipeline.script import ScriptPhaseMixin

__all__ = [
    "AudioPhaseMixin",
    "JobHooksMixin",
    "NotesMixin",
    "ReportPhaseMixin",
    "ResearchPhaseMixin",
    "ScriptPhaseMixin",
]
