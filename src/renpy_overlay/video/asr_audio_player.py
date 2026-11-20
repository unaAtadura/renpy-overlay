"""语音识别历史窗口的音频播放适配器：优先复用剪辑窗口的 SDL/FFmpeg 链路。

背景（听感不一致根因）：历史窗口原先用 Qt Multimedia 的 QMediaPlayer /
QAudioOutput 直接播放 16k 单声道 wav；剪辑窗口用 FFmpeg AudioResampler
转 s16/48kHz/stereo 后经 SDL2 callback 输出。两套后端在重采样、声道上混、
音量应用与设备路径上不同，同一个 ASR 记录听感（音量/清晰度/延迟）会漂移。

本模块提供：

- :func:`decode_wav_to_pcm`：把 asr.db 的 wav 用与剪辑解码器相同的
  ``AudioResampler(s16, stereo, 48kHz)`` 转成录音室目标 PCM；
- :class:`SdlClipAudioPlayer`：把该 PCM 写入剪辑同款 ``AudioRingBuffer``，
  经 ``SdlAudioOutput``（与剪辑窗口同一设备打开方式、1024 样本回调块、
  audioop 线性音量）播放；
- :class:`QtAudioPlayerAdapter`：PyAV/SDL2 不可用或 SDL 打开失败时的回退
  实现（保持历史窗口原有能力，不因新链路缺失而不可用）；
- :class:`SharedAudioPlayer`：按能力探测选择后端，SDL 失败自动回退 Qt。

线程约束：解码在 QThread 中执行（不阻塞 UI）；SDL 设备创建/关闭与
QTimer 轮询均在 Qt 主线程；SQLite 读取仍由窗口在主线程完成。
"""

from __future__ import annotations

import io
import logging
from importlib.util import find_spec

from PyQt6.QtCore import QBuffer, QByteArray, QObject, QThread, QTimer, pyqtSignal

from .audio_params import (
    AUDIO_CHANNELS,
    AUDIO_FRAME_BYTES,
    AUDIO_LAYOUT,
    AUDIO_RATE,
    AUDIO_SAMPLE_FORMAT,
    clamp_volume,
    volume_fraction,
)
from .av_media import av_available
from .clip.player.queues import AudioRingBuffer

logger = logging.getLogger("renpy_overlay.video.asr_audio_player")

#: SDL 回调块样本数（与剪辑 audio_output.DEFAULT_SAMPLES 一致）
DEFAULT_SDL_SAMPLES = 1024
#: 结束轮询周期（毫秒）：环形缓冲耗尽即视为播放结束
FINISH_POLL_MS = 50


def select_audio_backend(av_ready: bool, sdl_ready: bool) -> str:
    """播放后端选择（纯函数）：PyAV 与 SDL2 均可用才走剪辑同链路。"""
    return "sdl" if av_ready and sdl_ready else "qt"


def probe_audio_backend() -> str:
    """运行时能力探测：PyAV 可导入且 SDL2 包存在 → sdl，否则 qt。"""
    try:
        av_ready = bool(av_available())
    except Exception:  # pragma: no cover - 探测异常按不可用处理
        av_ready = False
    return select_audio_backend(av_ready, find_spec("sdl2") is not None)


def _plane_bytes(chunk) -> bytes:
    """取 AudioResampler 输出平面的有效字节（裁掉对齐 padding）。"""
    raw = bytes(chunk.planes[0])
    samples = getattr(chunk, "samples", None)
    if samples and samples * AUDIO_FRAME_BYTES < len(raw):
        raw = raw[: samples * AUDIO_FRAME_BYTES]
    return raw


def decode_wav_to_pcm(blob: bytes) -> bytes:
    """把 wav 字节转成剪辑同款 s16/48kHz/stereo PCM（纯后台，不碰 GUI）。

    单声道源由 FFmpeg 上混为等幅双声道（每个声道约 -3dB，与剪辑解码器
    对单声道素材的处理一致）；输入采样率不限，统一重采样到 48kHz。
    """
    import av

    with av.open(io.BytesIO(blob)) as src:
        if not src.streams.audio:
            raise ValueError("wav 无音频流")
        stream = src.streams.audio[0]
        resampler = av.AudioResampler(
            format=AUDIO_SAMPLE_FORMAT, layout=AUDIO_LAYOUT, rate=AUDIO_RATE
        )
        out = bytearray()
        for frame in src.decode(stream):
            for chunk in resampler.resample(frame):
                out.extend(_plane_bytes(chunk))
        for chunk in resampler.resample(None):  # flush 尾部重采样缓存
            out.extend(_plane_bytes(chunk))
    return bytes(out)


class _DecodeWorker(QThread):
    """wav → 目标 PCM 的后台解码线程（结果经信号回主线程）。"""

    ready = pyqtSignal(int, object)  # (generation, pcm bytes)
    failed = pyqtSignal(int, str)

    def __init__(self, generation: int, blob: bytes) -> None:
        super().__init__()
        self._generation = generation
        self._blob = blob

    def run(self) -> None:  # noqa: D102 - QThread 入口
        try:
            pcm = decode_wav_to_pcm(self._blob)
        except Exception as exc:  # 解码/格式异常统一回主线程提示
            self.failed.emit(self._generation, str(exc))
            return
        self.ready.emit(self._generation, pcm)


class SdlClipAudioPlayer(QObject):
    """与剪辑窗口同链路的单片音频播放器（预加载 PCM → SDL callback 输出）。

    ``on_finished``：自然播放结束回调；``on_failed``：解码/设备失败回调。
    接口与历史窗口原 QMediaPlayer 适配器一致：play_bytes / stop / set_volume。
    """

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.on_finished = None
        self.on_failed = None
        self._volume = 0  # 0-100（窗口音量条）
        self._generation = 0
        self._ring: AudioRingBuffer | None = None
        self._output = None  # SdlAudioOutput（延迟导入，避免无 SDL 环境导入失败）
        self._workers: set[_DecodeWorker] = set()
        self._sdl_ready = False
        self._playing = False
        self._timer = QTimer(self)
        self._timer.setInterval(FINISH_POLL_MS)
        self._timer.timeout.connect(self._on_poll)

    # ---- 对外接口 -----------------------------------------------------------

    def play_bytes(self, blob: bytes) -> None:
        """开始播放（先停旧任务；解码在后台线程完成后再开设备）。"""
        self.stop()
        self._generation += 1
        generation = self._generation
        worker = _DecodeWorker(generation, bytes(blob or b""))
        worker.ready.connect(self._on_decoded)
        worker.failed.connect(self._on_decode_failed)
        worker.finished.connect(self._on_worker_finished)
        self._workers.add(worker)
        worker.start()

    def stop(self) -> None:
        """停止播放并取消在途解码（不触发 on_finished）。"""
        self._generation += 1
        self._timer.stop()
        self._playing = False
        self._close_device()

    def set_volume(self, value: int) -> None:
        """设置音量（0-100 线性幅度；播放中实时生效）。"""
        self._volume = clamp_volume(value)
        if self._output is not None:
            self._output.set_volume(volume_fraction(self._volume))

    @property
    def backend(self) -> str:
        return "sdl"

    # ---- 解码与设备生命周期 ---------------------------------------------------

    def _on_worker_finished(self) -> None:
        worker = self.sender()
        if isinstance(worker, _DecodeWorker):
            self._workers.discard(worker)
            worker.deleteLater()

    def _on_decode_failed(self, generation: int, message: str) -> None:
        if generation != self._generation:
            return
        self._fail(f"音频解码失败：{message}")

    def _on_decoded(self, generation: int, pcm: object) -> None:
        if generation != self._generation:
            return  # 已被 stop/新播放取代
        data = bytes(pcm or b"")
        if not data:
            self._fail("解码结果为空")
            return
        ring = AudioRingBuffer(len(data))
        if ring.write(data) != len(data):
            self._fail("PCM 写入环形缓冲失败")
            return
        try:
            import sdl2

            if not self._sdl_ready:
                if sdl2.SDL_Init(sdl2.SDL_INIT_AUDIO) != 0:
                    err = sdl2.SDL_GetError().decode(errors="replace")
                    raise RuntimeError(f"SDL_Init(AUDIO) 失败：{err}")
                self._sdl_ready = True  # 与剪辑引擎一致：进程内保持初始化
            from .clip.player.audio_output import SdlAudioOutput

            output = SdlAudioOutput(
                ring,
                rate=AUDIO_RATE,
                channels=AUDIO_CHANNELS,
                samples=DEFAULT_SDL_SAMPLES,
                volume=volume_fraction(self._volume),
            )
            driver = sdl2.SDL_GetCurrentAudioDriver()
            driver_name = driver.decode(errors="replace") if driver else "unknown"
        except Exception as exc:
            self._fail(f"SDL 音频输出不可用：{exc}")
            return
        self._ring = ring
        self._output = output
        self._playing = True
        output.start()
        self._timer.start()
        duration_ms = len(data) / (AUDIO_RATE * AUDIO_FRAME_BYTES) * 1000.0
        logger.info(
            "语音识别历史播放：SDL2 链路 %dHz/%dch/s16（块 %d 样本），"
            "音量 %d%%，音频 %.0fms，驱动=%s，设备=系统默认",
            output.rate,
            output.channels,
            output.samples,
            self._volume,
            duration_ms,
            driver_name,
        )

    def _on_poll(self) -> None:
        if self._ring is not None and self._ring.level_bytes() <= 0:
            self._finish()

    def _finish(self) -> None:
        """自然播完：释放设备并回调（stop 不回调）。"""
        if not self._playing:
            return
        self._playing = False
        self._generation += 1  # 作废任何迟到解码
        self._timer.stop()
        self._close_device()
        if self.on_finished is not None:
            self.on_finished()

    def _fail(self, message: str) -> None:
        self._playing = False
        self._generation += 1
        self._timer.stop()
        self._close_device()
        logger.warning("语音识别历史播放失败（SDL 链路）：%s", message)
        if self.on_failed is not None:
            self.on_failed(message)

    def _close_device(self) -> None:
        if self._output is not None:
            self._output.close()
            self._output = None
        self._ring = None


class QtAudioPlayerAdapter(QObject):
    """回退实现：QMediaPlayer + QAudioOutput（原历史窗口播放方式）。"""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer

        self._player = QMediaPlayer(self)
        self._audio = QAudioOutput(self)
        self._player.setAudioOutput(self._audio)
        self._buffer = QBuffer(self)
        self.on_finished = None
        self._player.mediaStatusChanged.connect(self._on_status)

    def _on_status(self, status) -> None:
        from PyQt6.QtMultimedia import QMediaPlayer

        if status == QMediaPlayer.MediaStatus.EndOfMedia and self.on_finished:
            self.on_finished()

    def play_bytes(self, blob: bytes) -> None:
        try:
            from PyQt6.QtMultimedia import QMediaDevices

            device = QMediaDevices.defaultAudioOutput().description()
        except Exception:  # pragma: no cover - 设备枚举失败不影响播放
            device = "系统默认"
        logger.info(
            "语音识别历史播放：Qt Multimedia 回退链路（设备=%s；采样率/声道由后端协商），音量 %d%%",
            device,
            int(round(self._audio.volume() * 100)),
        )
        self._buffer.close()
        self._buffer.setData(QByteArray(blob))
        self._buffer.open(QBuffer.OpenModeFlag.ReadOnly)
        self._player.setSourceDevice(self._buffer)
        self._player.play()

    def stop(self) -> None:
        self._player.stop()

    def set_volume(self, value: int) -> None:
        """设置播放音量（0-100 刻度 → 线性幅度，与 SDL 链路同一曲线）。"""
        self._audio.setVolume(volume_fraction(value))


class SharedAudioPlayer(QObject):
    """优先 SDL/FFmpeg（剪辑同链路）；不可用或失败时回退 Qt Multimedia。"""

    def __init__(self, parent: QObject | None = None, backend: str | None = None) -> None:
        super().__init__(parent)
        self._backend = backend or probe_audio_backend()
        self._sdl: SdlClipAudioPlayer | None = None
        self._qt: QtAudioPlayerAdapter | None = None
        self._active = None
        self._volume = 0
        self._last_blob = b""
        self.on_finished = None
        self.on_failed = None
        if self._backend == "sdl":
            self._sdl = SdlClipAudioPlayer(self)
            self._sdl.on_finished = self._handle_finished
            self._sdl.on_failed = self._handle_sdl_failed
        logger.info("语音识别历史播放后端：%s", self.backend)

    @property
    def backend(self) -> str:
        return "sdl" if self._sdl is not None else "qt"

    def play_bytes(self, blob: bytes) -> None:
        self._last_blob = bytes(blob or b"")
        if self._sdl is not None:
            self._active = self._sdl
            try:
                self._sdl.play_bytes(self._last_blob)
                return
            except Exception as exc:  # 同步异常：立即走回退
                self._handle_sdl_failed(str(exc))
                return
        self._play_qt()

    def stop(self) -> None:
        self._active = None
        if self._sdl is not None:
            self._sdl.stop()
        if self._qt is not None:
            self._qt.stop()

    def set_volume(self, value: int) -> None:
        self._volume = clamp_volume(value)
        if self._sdl is not None:
            self._sdl.set_volume(self._volume)
        if self._qt is not None:
            self._qt.set_volume(self._volume)

    def close(self) -> None:
        self.stop()

    # ---- 内部：完成 / 失败 / 回退 ---------------------------------------------

    def _handle_finished(self) -> None:
        if self._active is None:
            return
        self._active = None
        if self.on_finished is not None:
            self.on_finished()

    def _handle_sdl_failed(self, message: str) -> None:
        logger.warning("语音识别历史：SDL 播放链路失败（%s），回退 Qt Multimedia", message)
        sdl = self._sdl
        self._sdl = None
        if sdl is not None:
            sdl.stop()  # 保留对象存活（在途解码线程仍可能持有其引用）
        self._play_qt()

    def _play_qt(self) -> None:
        try:
            if self._qt is None:
                adapter = QtAudioPlayerAdapter(self)
                adapter.on_finished = self._handle_finished
                self._qt = adapter
            self._active = self._qt
            self._qt.set_volume(self._volume)
            self._qt.play_bytes(self._last_blob)
        except Exception as exc:
            self._active = None
            logger.warning("语音识别历史：Qt Multimedia 播放失败：%s", exc)
            if self.on_failed is not None:
                self.on_failed(str(exc))


def create_audio_player(parent: QObject | None = None) -> SharedAudioPlayer:
    """创建历史窗口播放器（优先剪辑同链路，自动回退 Qt）。"""
    return SharedAudioPlayer(parent)


__all__ = [
    "QtAudioPlayerAdapter",
    "SdlClipAudioPlayer",
    "SharedAudioPlayer",
    "create_audio_player",
    "decode_wav_to_pcm",
    "probe_audio_backend",
    "select_audio_backend",
]
