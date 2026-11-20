"""音视频封装与截取：PyAV（进程内 FFmpeg 库）实现，替代外置 ffmpeg.exe。

选型（需求确认：不再依赖用户自备的 ffmpeg.exe，PyPI 的 av wheels 自带
FFmpeg 动态库，进程内调用、无子进程、无控制台窗口）：

- 可用性经 :func:`av_available` 惰性 import 探测（替代原 find_ffmpeg 的
  程序目录/PATH 探测）；缺失时录制/语音识别降级提示，不影响主程序；
- wav 截取：解码 + 重采样 16k 单声道 s16 → 内存 wav（BytesIO），失败/空
  输出返回 ``None``（与原 subprocess 版返回值语义一致）；
- 双流合并：视频流 packet copy + aac 音轨 → mp4；仅视频时退化为单流
  remux（mkv 中间容器 → mp4）；原 ``-shortest`` 语义 = 音频以视频流时长
  为上限截断（截短不补齐）；
- 录屏（gdigrab，libavdevice）见 :mod:`.screen_capture`：官方 wheels 自
  av 19 系实测已包含 libavdevice，输入/编码参数与原命令行逐项对应。

为什么截取终点按重采样输出样本数推进而非时间戳：``-ss`` 作为输入选项
重置时间戳后 ``-to`` 的参考点存在版本歧义，样本数计时语义唯一（与原
``-t`` 时长语义对应）。
"""

from __future__ import annotations

import io
import logging
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger("renpy_overlay.video.av_media")

#: 录制帧率：gdigrab 实时抓屏的稳妥值（过高易丢帧）
DEFAULT_RECORD_FPS = 30
#: 音轨截取输出规格：16k 单声道 s16le（ASR 够用且体积最小，~32KB/s）
ASR_SAMPLE_RATE = 16000
ASR_CHANNELS = 1
#: 归档音频：32-bit float WAV（pcm_f32le），保留源采样率/声道布局/样本格式
ARCHIVE_CODEC = "pcm_f32le"
ARCHIVE_SAMPLE_FORMAT = "flt"


@dataclass(frozen=True)
class ExtractedAudio:
    """一次解码产出的两种音频（送 API / 本地归档分离）。"""

    asr_wav: bytes  # 16k 单声道 s16 WAV（送 ASR）
    archive_wav: bytes | None  # 源规格 f32 WAV（归档；生成失败为 None）
    sample_rate: int  # 归档采样率（源采样率）
    channels: int  # 归档声道数（源声道数）
    sample_format: str = ARCHIVE_CODEC


def _clone_audio_frame(frame):
    """克隆音频帧（两个重采样器各消费一份，避免帧被移动后 EINVAL）。"""
    import av

    clone = av.AudioFrame.from_ndarray(
        frame.to_ndarray(), format=frame.format.name, layout=frame.layout.name
    )
    clone.sample_rate = frame.sample_rate
    clone.pts = frame.pts
    clone.time_base = frame.time_base
    return clone


def _import_av() -> None:
    """探测 PyAV 可导入性（集中一处，便于测试注入）。"""
    import av  # noqa: F401 - 仅探测，不使用


_AV_AVAILABLE: bool | None = None


def av_available(import_fn=_import_av) -> bool:
    """PyAV 是否可用（惰性 import 探测并缓存；诊断与降级判断用）。

    缺失时缓存 ``False``（import 结果进程内不变，无需重试）。
    ``import_fn`` 仅供离线测试注入（注入路径不触碰全局缓存）。
    """
    global _AV_AVAILABLE
    if import_fn is not _import_av:
        try:
            import_fn()
            return True
        except ImportError:
            return False
    if _AV_AVAILABLE is None:
        try:
            import_fn()
            _AV_AVAILABLE = True
        except ImportError:
            _AV_AVAILABLE = False
            logger.warning("PyAV 不可用（import 失败），视频功能降级")
    return _AV_AVAILABLE


def normalize_range(start_s: float, end_s: float) -> tuple[float, float] | None:
    """整理截取区间：终点早于起点自动交换（需求）；间隔为 0 视为无效。

    返回 ``(start, end)``（start < end）或 ``None``（调用方不发起请求）。
    """
    start_s, end_s = float(start_s), float(end_s)
    if start_s > end_s:
        start_s, end_s = end_s, start_s
    if end_s - start_s <= 0:
        return None
    return start_s, end_s


def extract_wav(
    *,
    video_path: str | Path,
    start_s: float,
    end_s: float,
    open_fn=None,
) -> bytes | None:
    """截取 ``[start_s, end_s]`` 音频轨为 16k 单声道 wav 字节；失败/空返回 ``None``。

    兼容入口：只产出送 ASR 的规格，不生成归档音频；剪辑「语音识别」
    需同时归档时调用 :func:`extract_audio`（``include_archive=True``）。
    """
    extracted = extract_audio(
        video_path=video_path, start_s=start_s, end_s=end_s, include_archive=False, open_fn=open_fn
    )
    return extracted.asr_wav if extracted is not None else None


def extract_audio(
    *,
    video_path: str | Path,
    start_s: float,
    end_s: float,
    include_archive: bool = False,
    open_fn=None,
) -> ExtractedAudio | None:
    """一次解码产出送 ASR 的 16k mono s16 WAV，可选源规格 f32 归档 WAV。

    归档路径（``include_archive=True``）：解码后仅把样本格式转 f32（整数
    源按 /32768 归一化，f32 源直通），**保留源采样率与源声道布局**，用 WAV
    ``pcm_f32le`` 封装；不二次有损压缩、不做降采样/下混/量化降位。

    同一帧同时喂两个重采样器，避免解码两次造成样本/时间轴偏差。归档
    生成失败只记日志并令 ``archive_wav=None``，不影响 ASR 结果。
    """
    import av

    rng = normalize_range(start_s, end_s)
    if rng is None:
        logger.warning("音频截取区间无效（start=%s，end=%s）", start_s, end_s)
        return None
    start, duration = rng[0], rng[1] - rng[0]
    if open_fn is None:
        open_fn = av.open
    try:
        with open_fn(str(video_path)) as src:
            if not src.streams.audio:
                logger.error("音频截取失败（无音频流）：%s", video_path)
                return None
            audio = src.streams.audio[0]
            # seek 只到关键帧：起点按流时基换算，解码循环内 pts 裁剪对齐
            src.seek(int(start / audio.time_base), stream=audio, backward=True)
            source_rate = int(audio.rate)
            source_layout = _native_layout(audio.layout)
            source_channels = int(audio.layout.nb_channels)
            asr_resampler = av.AudioResampler(format="s16", layout="mono", rate=ASR_SAMPLE_RATE)
            archive_resampler = (
                av.AudioResampler(
                    format=ARCHIVE_SAMPLE_FORMAT,
                    layout=source_layout,
                    rate=source_rate,
                )
                if include_archive
                else None
            )
            asr_buf = io.BytesIO()
            archive_buf = io.BytesIO() if include_archive else None
            with ExitStack() as stack:
                asr_dst = stack.enter_context(open_fn(asr_buf, "w", format="wav"))
                asr_out = asr_dst.add_stream("pcm_s16le", rate=ASR_SAMPLE_RATE)
                asr_out.layout = "mono"
                archive_ok = include_archive
                archive_dst = archive_out = None
                if archive_ok:
                    try:
                        archive_dst = stack.enter_context(open_fn(archive_buf, "w", format="wav"))
                        archive_out = archive_dst.add_stream(ARCHIVE_CODEC, rate=source_rate)
                        archive_out.layout = source_layout
                    except Exception as exc:
                        logger.warning(
                            "归档音频初始化失败（%s），本次仅送 ASR：%s",
                            video_path,
                            exc,
                        )
                        archive_ok = False
                        archive_buf = None
                produced = 0
                limit = int(duration * ASR_SAMPLE_RATE)
                for frame in src.decode(audio):
                    if frame.time is not None and frame.time < start:
                        continue  # 关键帧提前量：丢弃起点之前的部分
                    if archive_ok and archive_resampler is not None and archive_out is not None:
                        try:
                            # 归档与 ASR 各用一份克隆帧：重采样器会消费/移动帧，
                            # 同一帧喂两次会 EINVAL；归档失败不影响 ASR。
                            for piece in archive_resampler.resample(_clone_audio_frame(frame)):
                                for packet in archive_out.encode(piece):
                                    archive_dst.mux(packet)
                        except Exception as exc:
                            logger.warning(
                                "归档音频编码失败（%s），本次仅送 ASR：%s",
                                video_path,
                                exc,
                            )
                            archive_ok = False
                            archive_buf = None
                    for piece in asr_resampler.resample(frame):
                        produced += piece.samples
                        for packet in asr_out.encode(piece):
                            asr_dst.mux(packet)
                    if produced >= limit:
                        break
                if archive_ok and archive_resampler is not None and archive_out is not None:
                    for piece in archive_resampler.resample(None):  # flush 尾部缓存
                        for packet in archive_out.encode(piece):
                            archive_dst.mux(packet)
                    for packet in archive_out.encode(None):
                        archive_dst.mux(packet)
                for piece in asr_resampler.resample(None):  # flush 尾部缓存
                    for packet in asr_out.encode(piece):
                        asr_dst.mux(packet)
                for packet in asr_out.encode(None):
                    asr_dst.mux(packet)
        asr_data = asr_buf.getvalue()
        if not asr_data:
            logger.error("音频截取失败（空输出）：%s", video_path)
            return None
        archive_data = archive_buf.getvalue() if (archive_ok and archive_buf is not None) else None
        if include_archive and not archive_data:
            logger.warning("归档音频为空（%s），本次仅送 ASR", video_path)
            archive_data = None
        logger.info(
            "音频截取完成：%s [%s, %s] -> ASR %d 字节，归档 %s",
            video_path,
            start_s,
            end_s,
            len(asr_data),
            f"{len(archive_data)} 字节" if archive_data else "未生成",
        )
        return ExtractedAudio(
            asr_wav=asr_data,
            archive_wav=archive_data,
            sample_rate=source_rate,
            channels=source_channels,
            sample_format=ARCHIVE_CODEC,
        )
    except Exception as exc:  # 解码/封装/IO 异常统一收敛为失败（行为同原版）
        logger.error("音频截取失败（%s）：%s", video_path, exc)
        return None


def _native_layout(layout) -> str:
    """归一化音频布局为 FFmpeg native 布局名。

    wav 等容器读回的布局常为非命名形式（如 ``'2 channels'``，容器头未携带
    channel mask），而 FFmpeg 8 系的 aac 等编码器只接受 native 命名布局
    （否则 ``avcodec_open2`` 返回 EINVAL）——按声道数映射，录制场景的
    mono/stereo 均在表内。
    """
    native = _NATIVE_LAYOUTS.get(int(layout.nb_channels))
    return native if native is not None else str(layout.name)


#: 声道数 → FFmpeg native 布局名（av_channel_layout_describe 对非命名布局
#: 只返回 'N channels' 描述串，无法直接作编码器布局）
_NATIVE_LAYOUTS = {
    1: "mono",
    2: "stereo",
    3: "2.1",
    4: "4.0",
    5: "5.0",
    6: "5.1",
    7: "6.1",
    8: "7.1",
}


def merge_streams(
    *,
    video_path: str | Path,
    audio_path: str | Path | None,
    out_path: str | Path,
    open_fn=None,
) -> bool:
    """停止阶段封装执行（双流合并或仅视频 remux）；失败返回 ``False``。

    ``audio_path`` 为 None 时退化为单流 remux（mkv 中间容器 → mp4，流 copy
    秒级完成）；双流 = 视频流 packet copy + aac 音轨，音频以视频包实际
    终点为上限（对应原 ``-shortest``：截短不补齐；mkv 容器级 duration
    不可靠，逐包取终点）。失败时不清理半成品输出文件（与原实现一致，
    由调用方回退保留 mkv 中间容器）。
    ``open_fn`` 仅供离线测试注入。
    """
    from fractions import Fraction

    import av

    if open_fn is None:
        open_fn = av.open
    try:
        with open_fn(str(video_path)) as src_video:
            with open_fn(str(out_path), "w") as dst:
                v_in = src_video.streams.video[0]
                v_out = dst.add_stream_from_template(v_in)
                # 音频流须在首个包 mux（触发 header 写入）前添加并配置；
                # 容器生命周期手动管理（早于视频 mux 打开，finally 统一关闭）
                src_audio = src_audio_cm = None
                a_in = resampler = a_out = None
                try:
                    if audio_path is not None:
                        src_audio_cm = open_fn(str(audio_path))
                        src_audio = src_audio_cm.__enter__()
                        a_in = src_audio.streams.audio[0]
                        # 布局归一化后配置编码器与重采样（见 _native_layout）
                        layout = _native_layout(a_in.layout)
                        a_out = dst.add_stream("aac", rate=a_in.rate)
                        a_out.layout = layout  # mux 前置属性（av 19 API）
                        # 流时基须显式给定，否则 PyAV 的 mux rebase 遇
                        # 0/1 时基报错（Cannot rebase to zero time）
                        a_out.time_base = Fraction(1, a_in.rate)
                        resampler = av.AudioResampler(format="fltp", layout=layout, rate=a_in.rate)
                    video_end_s = 0.0
                    base_pts = None
                    for packet in src_video.demux(v_in):
                        if packet.dts is None:
                            continue  # flush 占位包不写入
                        # 时间戳归零：gdigrab 用系统启动起的墙钟 pts，与音频流
                        # （零起点）不同空间，交错 mux 会 EINVAL；原 ffmpeg 的
                        # mov muxer 默认同样把起始 dts 平移到零
                        if base_pts is None:
                            base_pts = packet.pts
                        if packet.pts is not None:
                            packet.pts -= base_pts
                        packet.dts -= base_pts
                        if packet.pts is not None:
                            end_s = float(packet.pts * packet.time_base) + (
                                float(packet.duration * packet.time_base)
                                if packet.duration
                                else 0.0
                            )
                            video_end_s = max(video_end_s, end_s)
                        packet.stream = v_out
                        dst.mux(packet)
                    if a_out is not None:
                        for frame in src_audio.decode(a_in):
                            if video_end_s and frame.time >= video_end_s:
                                break  # -shortest：视频流结束时截断
                            for piece in resampler.resample(frame):
                                for p in a_out.encode(piece):
                                    dst.mux(p)
                        for p in a_out.encode(None):  # flush 尾包
                            dst.mux(p)
                finally:
                    if src_audio_cm is not None:
                        src_audio_cm.__exit__(None, None, None)
        logger.info("双流合并完成：%s", out_path)
        return True
    except Exception as exc:  # 解码/编码/IO 异常统一收敛为失败（行为同原版）
        logger.error("双流合并失败（%s）：%s", out_path, exc)
        return False
