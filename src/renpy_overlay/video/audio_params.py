"""音频输出共享参数与音量映射（剪辑引擎 / 语音识别历史窗口共用）。

两处播放必须使用同一套目标格式与音量语义，避免 Qt Multimedia 与 SDL2
后端各自重采样 / 声道转换 / 音量曲线造成听感差异：

- 目标格式：s16 交错双声道 48kHz（剪辑解码器与 SDL 设备一致）；
- 音量：0-100 整数刻度 → 线性幅度 0.0-1.0（SDL 侧 audioop 线性缩放）。
"""

from __future__ import annotations

#: 输出采样率（剪辑解码重采样目标与 SDL 设备请求一致）
AUDIO_RATE = 48_000
#: 输出声道数（立体声：单声道源由 FFmpeg 上混为双声道等幅）
AUDIO_CHANNELS = 2
#: 输出布局名（PyAV AudioResampler 用）
AUDIO_LAYOUT = "stereo"
#: 输出样本格式（SDL AUDIO_S16SYS 与之对应）
AUDIO_SAMPLE_FORMAT = "s16"
#: 单个交错立体声样本字节数（2 声道 × 16bit）
AUDIO_FRAME_BYTES = AUDIO_CHANNELS * 2


def clamp_volume(value: int) -> int:
    """音量刻度钳制到 0..100（纯函数）。"""
    return max(0, min(100, int(value)))


def volume_fraction(value: int) -> float:
    """音量刻度 → 0.0..1.0 线性幅度（纯函数；两窗口共用同一曲线）。"""
    return clamp_volume(value) / 100.0
