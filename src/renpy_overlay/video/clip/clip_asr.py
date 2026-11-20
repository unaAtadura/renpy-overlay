"""剪辑窗口「语音识别」按钮的纯逻辑与后台任务（单片切片 ASR + 翻译）。

流程（需求：剪辑窗口新增「语音识别」快捷按钮）：

1. 播放指针所在切片（波形图标记，左闭右开命中）→ :func:`segment_at_position`；
2. 后台线程一次解码同时得到两种音频：送 ASR 的 16k 单声道 s16 WAV，
   以及保留源采样率/声道/f32 的归档 WAV（:func:`av_media.extract_audio`）；
3. 送 ``model_asr`` 对应模型转写（ASR 三键经 :func:`asr.resolve_asr_options`
   回退链解析）；
4. 识别文本送主链路 ``model`` 翻译（目标语言由 ``system_prompt`` 决定）；
5. 仅当识别+翻译成功后，结果经 ``finished_ok`` 回主线程，由窗口把
   **归档 WAV** 写入 asr.db（SQLite 连接只在 Qt 主线程使用）。

送 API 与落库音频彻底分离：API 失败/空结果不落库；归档生成失败时仍
完成识别与翻译，但窗口不会入库（只保留日志结果）。

线程与互斥：``ClipAsrWorker`` 为 QThread，经宿主注入的 ``api_acquire`` /
``api_release`` 占用「同时仅一个 API 请求」互斥槽（与制作字幕同模式），
结束/失败在 ``finally`` 释放；进度经 ``progress`` 信号回主线程写入日志
区域的进度通道。异常统一收敛为 ``failed`` 信号（不抛出、不崩溃）。

离线测试：纯函数与 worker 均可直接调用（``run()`` 同步执行 + monkeypatch
网络/音轨函数），不实例化真实窗口。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from PyQt6.QtCore import QThread, pyqtSignal

from ...translator import TranslationError, translate_text
from ..asr import recognize_audio, resolve_asr_options
from ..av_media import extract_audio
from .editing.interfaces import ClipSegment

logger = logging.getLogger("renpy_overlay.video.clip.clip_asr")


@dataclass(frozen=True)
class ClipAsrResult:
    """单片切片识别+翻译结果（主线程落库载荷）。"""

    start_ms: int
    end_ms: int
    archive_wav: bytes | None  # 归档音频（源规格 f32 WAV；失败为 None）
    text: str  # ASR 原文
    translation: str  # 翻译文本
    duration_s: int  # 切片时长（秒，四舍五入且至少 1 秒）
    archive_sample_rate: int = 0  # 归档采样率（源采样率）
    archive_channels: int = 0  # 归档声道数（源声道数）
    archive_sample_format: str = "pcm_f32le"  # 归档 WAV 编码


def segment_at_position(segments: list[ClipSegment], position_ms: int) -> ClipSegment | None:
    """播放指针所在切片（纯函数，左闭右开 ``start <= pos < end``）。

    「波形图上当前播放指针所在的那个切片片段」的定位口径：起点包含、
    终点不包含（切片相接时终点位置归下一片）。无命中返回 ``None``。
    """
    position = int(position_ms)
    for seg in segments:
        if seg.start_ms <= position < seg.end_ms:
            return seg
    return None


def clip_asr_button_enabled(segments: list[ClipSegment], busy: bool = False) -> bool:
    """「语音识别」按钮可用态（纯函数）：无切片标记或任务进行中均置灰。"""
    return bool(segments) and not busy


def segment_duration_s(start_ms: int, end_ms: int) -> int:
    """切片时长换算为秒（纯函数）：四舍五入（half-up），最少 1 秒。"""
    span_ms = max(0, int(end_ms) - int(start_ms))
    return max(1, (span_ms + 500) // 1000)


class ClipAsrWorker(QThread):
    """后台执行单片切片「截取音频 → ASR → 翻译」，结果经信号回主线程。"""

    progress = pyqtSignal(str)  # 进度说明（日志区域进度通道）
    finished_ok = pyqtSignal(object)  # ClipAsrResult
    failed = pyqtSignal(str)

    def __init__(
        self,
        segment: ClipSegment,
        video_path: str,
        config,  # 宿主 Config（ASR 三键回退链 + 翻译主链/提示词/超时）
        api_acquire=None,
        api_release=None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._segment = segment
        self._video_path = video_path
        self._config = config
        self._api_acquire = api_acquire
        self._api_release = api_release
        self._stop = False

    def stop(self) -> None:
        """请求协作停止（在阶段切换点生效；进行中的网络请求不可中断）。"""
        self._stop = True

    def run(self) -> None:  # noqa: D102 - QThread 入口
        span = f"切片 [{self._segment.start_ms}-{self._segment.end_ms}ms]"
        if self._api_acquire is not None:
            self._api_acquire()
        try:
            cfg = self._config
            asr_base_url, asr_model, asr_api_key = resolve_asr_options(cfg)
            self.progress.emit(f"{span} 音频截取中…")
            extracted = extract_audio(
                video_path=self._video_path,
                start_s=self._segment.start_ms / 1000.0,
                end_s=self._segment.end_ms / 1000.0,
                include_archive=True,
            )
            if extracted is None or not extracted.asr_wav:
                raise RuntimeError("切片音频截取失败（无音频轨或区间无效）")
            wav = extracted.asr_wav
            if extracted.archive_wav is None:
                self.progress.emit(f"{span} 归档音频生成失败，本次结果将不入库")
            if self._stop:
                self.progress.emit(f"{span} 已停止（未发起识别）")
                return
            self.progress.emit(f"{span} ASR 识别中（{asr_model or '<主链路模型>'}）…")
            text = recognize_audio(
                wav,
                base_url=asr_base_url,
                api_key=asr_api_key,
                model=asr_model,
                timeout=cfg.api_timeout,
                enable_thinking=cfg.enable_thinking,
                reasoning_effort=cfg.reasoning_effort,
            )
            if self._stop:
                self.progress.emit(f"{span} 已停止（识别完成，未翻译）")
                return
            self.progress.emit(f"{span} ASR 完成（{len(text)} 字），翻译中…")
            translation = translate_text(
                text,
                base_url=cfg.api_base_url,
                api_key=cfg.api_key,
                model=cfg.model,
                system_prompt=cfg.system_prompt,
                timeout=cfg.api_timeout,
                enable_thinking=cfg.enable_thinking,
                reasoning_effort=cfg.reasoning_effort,
            )
            self.progress.emit(f"{span} 翻译完成，准备写入 asr.db…")
            self.finished_ok.emit(
                ClipAsrResult(
                    start_ms=self._segment.start_ms,
                    end_ms=self._segment.end_ms,
                    archive_wav=extracted.archive_wav,
                    text=text,
                    translation=translation,
                    duration_s=segment_duration_s(self._segment.start_ms, self._segment.end_ms),
                    archive_sample_rate=extracted.sample_rate,
                    archive_channels=extracted.channels,
                    archive_sample_format=extracted.sample_format,
                )
            )
        except (TranslationError, RuntimeError, ValueError) as exc:
            # EndpointUnavailable 是 TranslationError 子类，一并收敛
            self.failed.emit(str(exc))
        except Exception as exc:  # 网络/解析/IO 等未预期异常统一收敛，不崩溃
            logger.exception("剪辑语音识别任务异常")
            self.failed.emit(f"未预期错误：{exc}")
        finally:
            if self._api_release is not None:
                self._api_release()


__all__ = [
    "ClipAsrResult",
    "ClipAsrWorker",
    "clip_asr_button_enabled",
    "segment_at_position",
    "segment_duration_s",
]
