"""语音识别历史音频播放链路的离线验证：共享参数/后端选择/重采样目标。

不构造真实 QWidget、不打开真实音频设备、不发网络请求；只验证与剪辑
窗口统一的关键参数和 wav → PCM 转换结果。
"""

from __future__ import annotations

import io
import math
import struct
import wave

import pytest

from renpy_overlay.video.asr_audio_player import decode_wav_to_pcm, select_audio_backend
from renpy_overlay.video.audio_params import (
    AUDIO_CHANNELS,
    AUDIO_FRAME_BYTES,
    AUDIO_RATE,
    clamp_volume,
    volume_fraction,
)


def test_select_audio_backend_requires_av_and_sdl():
    """只有 PyAV 与 SDL2 均可用才走剪辑同链路；否则回退 Qt Multimedia。"""
    assert select_audio_backend(True, True) == "sdl"
    assert select_audio_backend(True, False) == "qt"
    assert select_audio_backend(False, True) == "qt"
    assert select_audio_backend(False, False) == "qt"


def test_volume_fraction_is_shared_linear_curve():
    """两个窗口共用 0-100 → 0.0-1.0 线性音量映射。"""
    assert clamp_volume(-5) == 0
    assert clamp_volume(150) == 100
    assert volume_fraction(0) == 0.0
    assert volume_fraction(50) == 0.5
    assert volume_fraction(100) == 1.0
    assert volume_fraction(150) == 1.0


def _make_wav(rate: int = 16_000, frames: int = 1600) -> bytes:
    """生成 16k 单声道 s16 正弦 wav（0.1s 440Hz），用于重采样目标验证。"""
    samples = [int(10_000 * math.sin(2 * math.pi * 440 * i / rate)) for i in range(frames)]
    payload = b"".join(struct.pack("<h", value) for value in samples)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(payload)
    return buf.getvalue()


def test_decode_wav_to_pcm_targets_clip_format():
    """asr.db wav → 剪辑同款 s16/48kHz/stereo；单声道上混为等幅双声道。"""
    pytest.importorskip("av")
    pcm = decode_wav_to_pcm(_make_wav())
    assert pcm, "应产出 PCM"
    assert len(pcm) % AUDIO_FRAME_BYTES == 0
    # 0.1s @ 16k → 0.1s @ 48k，允许重采样器少量边界样本差
    expected = int(0.1 * AUDIO_RATE) * AUDIO_FRAME_BYTES
    assert abs(len(pcm) - expected) <= AUDIO_FRAME_BYTES * 1024
    values = struct.unpack(f"<{len(pcm) // 2}h", pcm)
    left = values[0::AUDIO_CHANNELS]
    right = values[1::AUDIO_CHANNELS]
    assert left == right, "单声道源应等幅上混到左右声道"
    assert any(left), "上混后不应为全静音"


def _make_f32_wav(rate: int = 44_100, frames: int = 4410, value: float = 0.25) -> bytes:
    """生成 44.1k 双声道 f32 WAV（归档格式），用于播放端回读验证。"""
    import av

    buf = io.BytesIO()
    with av.open(buf, "w", format="wav") as container:
        stream = container.add_stream("pcm_f32le", rate=rate, layout="stereo")
        frame = av.AudioFrame(format="flt", layout="stereo", samples=frames)
        frame.sample_rate = rate
        frame.pts = 0
        frame.planes[0].update(struct.pack("<f", value) * (AUDIO_CHANNELS * frames))
        for packet in stream.encode(frame):
            container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)
    return buf.getvalue()


def test_decode_wav_to_pcm_reads_f32_archive():
    """归档 f32 WAV 可回读，并统一转成 s16/48kHz/stereo 供历史窗口播放。"""
    pytest.importorskip("av")
    pcm = decode_wav_to_pcm(_make_f32_wav())
    assert pcm and len(pcm) % AUDIO_FRAME_BYTES == 0
    expected = int(0.1 * AUDIO_RATE) * AUDIO_FRAME_BYTES
    assert abs(len(pcm) - expected) <= AUDIO_FRAME_BYTES * 1024
    values = struct.unpack(f"<{len(pcm) // 2}h", pcm)
    assert abs(values[0] - 8192) < 200, "0.25 幅度应还原为约 +8192"
    assert abs(values[1] - 8192) < 200
    assert values[0::AUDIO_CHANNELS] == values[1::AUDIO_CHANNELS]
