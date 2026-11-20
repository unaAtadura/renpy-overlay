"""视频功能独立包：全屏录制（含系统音频）/ 视频剪辑（:mod:`.clip`）/
语音识别（ASR）/ 实时语音识别。

需求（.raw_plans/future_视频录制.txt）：为难以暂停截图的场景提供兜底方案，
并额外支持 ASR。设计约束（与 :mod:`renpy_overlay.song_recognition` 同风格）：

- 纯后台能力（录制/截取/ASR 客户端/存储）与窗口（剪辑器/历史）分离，
  各文件原子级功能，窗口之间互不依赖；
- PyAV 由项目自带（进程内 FFmpeg 库，无需用户自备 ffmpeg.exe）：缺失时
  录制/语音识别降级提示，不影响主程序与其他功能（:mod:`.av_media`）；
- 录制为双流方案：PyAV gdigrab 纯视频（:mod:`.screen_capture`）+ Python
  环回录音（复用识曲的 soundcard / pyaudiowpatch / pyaudio 三重回退，
  :mod:`.audio_capture`），停止时合并为带 aac 音轨的 mp4（:mod:`.recorder`）；
- ASR 走 OpenAI 兼容 ``chat/completions`` + ``input_audio``（:mod:`.asr`），
  与翻译/识曲/对话各走独立功能域（feat/api-concurrency，宿主实现）；
- 实时语音识别（ASR-RT，:mod:`.asr_rt`）：DashScope 实时流式识别（开关式
  后台功能，AsrRtController 自持状态），识别结果只写入
  :class:`AsrRtContextBuffer` 后台缓冲（不上屏、不占正文、不阻塞其他 API），
  不入 asr.db（需求：防止数据库过度膨胀）；
- 非实时识别结果落 ``renpy_overlay_cache/asr.db``（:mod:`.asr_store`）：
  当前仅剪辑窗口「语音识别」按钮写入单片结果（音频/原文/译文/时长），
  批量字幕制作不落库；
- 视频剪辑（:mod:`.clip`，自独立实验项目 videocut 迁入）：SDL2 播放引擎 +
  时间轴/声波图/切片/撤销 + 双语字幕制作（逐切片 ASR+翻译）+ 导出；
  配置走宿主 config.json，制作字幕占用剪辑域局部槽，不阻塞前台 API。
"""

from .asr_history_window import AsrHistoryWindow
from .asr_rt import (
    ASR_RT_OFF_HINT,
    ASR_RT_OFF_TEXT,
    ASR_RT_ON_HINT,
    ASR_RT_ON_TEXT,
    AsrRtController,
    OpenAICompatRealtimeASR,
    openai_base_url_to_ws_url,
    resolve_asr_rt_options,
)
from .asr_rt_context import AsrRtContextBuffer
from .asr_store import AsrStore
from .asr_store import open_store as open_asr_store
from .audio_capture import RECORD_AVAILABLE
from .av_media import av_available
from .recorder import VideoRecorder

__all__ = [
    "ASR_RT_OFF_HINT",
    "ASR_RT_OFF_TEXT",
    "ASR_RT_ON_HINT",
    "ASR_RT_ON_TEXT",
    "AsrHistoryWindow",
    "AsrRtContextBuffer",
    "AsrRtController",
    "AsrStore",
    "OpenAICompatRealtimeASR",
    "RECORD_AVAILABLE",
    "VideoRecorder",
    "av_available",
    "open_asr_store",
    "openai_base_url_to_ws_url",
    "resolve_asr_rt_options",
]
