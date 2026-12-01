"""VoxRec 统一异常层级。"""


class VoxRecError(Exception):
    """所有 VoxRec 业务异常的基类。"""


class SearchError(VoxRecError):
    """搜索服务异常。"""


class ReportError(VoxRecError):
    """报告生成异常。"""


class ScriptError(VoxRecError):
    """脚本生成异常。"""


class TTSError(VoxRecError):
    """TTS 语音合成异常。"""


class AudioSynthesisError(VoxRecError):
    """音频拼接异常。"""
