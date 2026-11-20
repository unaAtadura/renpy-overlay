"""解码 worker：异步 Seek（最新胜出）+ 多帧预解码。

线程模型（全部 av 操作限定在 worker 线程，PyAV 对象非线程安全）：

- 请求优先级：stop > open > seek latch > play/pause 命令 > 播放推进。
- seek 为异步 latch：UI 线程只写最新目标（连拖只保留最终值），worker
  在包间隙检查 latch 并中断当前解码——最新胜出，风暴从源头合并。
- 双缓冲/多帧预解码：worker 恒把视频帧队列填到上限（默认 8 帧）、
  音频环填到水位（打开/播放态维持 AUDIO_WATERMARK_MS），渲染线程按
  主时钟节拍消费，互不阻塞。
- 音视频独立 demux（双容器句柄）：音频供给按自身 pts 推进，与视频
  包的物理交错顺序彻底解耦——单遍混流 demux 下，包交错劣化的文件
  （实测 CRF18 重编码产物中段音频滞后 >1s）会让音频供给时序随文
  件布局偏移，触发周期性断供与时钟重跳；独立 demux 后任意交错质
  量的文件均按 pts 正确供给（双迭代器共享容器会互相吞包——前代
  实测教训，故各开容器句柄）。快进沿途音频由独立迭代器天然管理。
- seek 后音频对齐：丢弃 pts 早于 seek 目标的音频帧（音频与视频按
  关键帧各自起步，不裁剪会有最长一个 GOP 的偏差）。

离线测试：open_fn / resampler_factory / 帧转换器均可注入，DecodeContext
可不启线程同步驱动。
"""

from __future__ import annotations

import itertools
import logging
import os
import threading
import time
from dataclasses import dataclass

from ...audio_params import (
    AUDIO_LAYOUT,
    AUDIO_RATE,
    AUDIO_SAMPLE_FORMAT,
)
from .keyframe_index import KeyframeIndex, build_index, load_cached, save
from .queues import AudioRingBuffer, BoundedFrameQueue, QueueAborted
from .source_filter import CachedSource, PageCache
from .sync_clock import frame_time_ms, media_duration_ms, stream_fps

logger = logging.getLogger("renpy_overlay.video.clip.player.decoder")

#: 音频输出标准参数：worker 重采样目标（16bit 交错双声道 48kHz，取自 audio_params）
#: （AUDIO_RATE 由共享模块导出）
#: 音频目标水位（毫秒）：低于该值 worker 持续预解码填充。取值需
#: 远大于实时供给的临界平衡余量：播放态 worker 供给速率 ≈ 消费速率
#:（1x 实时），水位过薄时任何抖动（GC/Qt 主线程忙）都会断供——
#: 断供即音频时钟基准重跳，表现为视频成片段跳跃 + 周期性爆音
#:（实测 800ms 在主线程忙时数秒级周期性耗尽，提升到 1200ms）
AUDIO_WATERMARK_MS = 1_200
#: seek 落定后的预填充水位（毫秒）：低水位快启（目标帧尽快流动），
#: 播放恢复后由持续解码自然补足
_SEEK_AUDIO_WATERMARK_MS = 200
#: 音频缓冲容量（毫秒）：水位 × 2.5 兜底突发
AUDIO_CAPACITY_MS = 3_000
#: 预填充目标：打开/seek 落定后至少填满的视频帧数
PREFILL_FRAMES = 2
#: 音频帧丢弃容差（毫秒）：seek 后 pts 早于目标该容差的音频帧丢弃
AUDIO_ALIGN_TOLERANCE_MS = 30

PLAY = "play"
PAUSE = "pause"

#: 全局解码代数号：跨媒体实例单调递增（换片后 gen 不与旧帧撞车）
_GEN_COUNTER = itertools.count(1)


class SeekLatch:
    """异步 seek 请求锁存（最新胜出；线程安全，纯逻辑可单测）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._target_ms: int | None = None

    def request(self, target_ms: int) -> None:
        with self._lock:
            self._target_ms = max(0, int(target_ms))

    def pop(self) -> int | None:
        """取走当前挂起目标（无则 None）；一次消费后清零。"""
        with self._lock:
            target, self._target_ms = self._target_ms, None
            return target


@dataclass
class MediaInfo:
    """媒体元数据（worker 打开后回报主线程）。"""

    path: str
    fps: float
    duration_ms: int
    has_audio: bool
    width: int
    height: int
    keyframes: int
    index_source: str  # "cache" | "scan"
    audio_ring_head_ms: int = -1  # 打开补音频后环内最老样本 pts（时钟基线；无则 -1）


@dataclass
class VideoFrame:
    """渲染流水线帧：pts（毫秒）+ 转换后的像素载荷 + 代数号。"""

    pts_ms: int
    payload: object  # 真实路径为 av 帧（yuv420p 直传）；测试可注入任意对象
    gen: int


class DecodeContext:
    """worker 侧解码上下文（仅 worker 线程访问；可注入桩对象同步驱动）。

    hooks 经构造注入：open_fn（av.open）、resampler_factory、
    on_first_frame / on_seek_done（暂停态信箱帧回调）、clock_ms。
    """

    def __init__(
        self,
        *,
        vqueue: BoundedFrameQueue,
        ring: AudioRingBuffer,
        stats=None,
        open_fn=None,
        resampler_factory=None,
        convert_frame=None,
        on_display_frame=None,
        on_audio_written=None,
        on_audio_flushed=None,
        clock_ms=None,
    ) -> None:
        self._vqueue = vqueue
        self._ring = ring
        self._stats = stats
        self._open_fn = open_fn
        self._resampler_factory = resampler_factory
        self._convert = convert_frame or (lambda f: f)
        self._on_display_frame = on_display_frame or (lambda frame: None)
        self._on_audio_written = on_audio_written or (lambda pts_ms, n: None)
        self._on_audio_flushed = on_audio_flushed or (lambda: None)
        self._clock_ms = clock_ms or (lambda: time.monotonic() * 1000.0)
        self.source: CachedSource | None = None
        self.audio_source: CachedSource | None = None  # 音频独立容器（交错解耦）
        self.container = None
        self.audio_container = None
        self.video_stream = None
        self.audio_stream = None
        self.index: KeyframeIndex | None = None
        # 索引解析完成信号：缓存命中（同步就绪）/后台构建成功/后台构建失败
        # 三条路径均置位——调用方（测试/诊断）可确定性等待，而非轮询时间窗；
        # open() 仍不阻塞（置位前调用方的 wait 由调用方自行决定）
        self._index_ready = threading.Event()
        # 后台索引构建线程句柄（None = 无后台构建；诊断用，可按需 join）
        self._index_thread: threading.Thread | None = None
        # 当前索引解析目标与构建代号：换片/释放令其失效，旧构建不误回填/
        # 不误置位（代号而非仅 path 比较，同一路径重开也能作废旧构建）
        self._index_path: str | None = None
        self._index_build_gen = 0
        self.info: MediaInfo | None = None
        self.fps = 30.0
        self.duration_ms = -1
        self.gen = next(_GEN_COUNTER)  # 全局递增代数号：seek/open 换代不重置（渲染侧丢陈帧无撞车）
        self.eof = False
        self._vpackets = None  # 视频 demux 流（独立迭代器）
        self._apackets = None  # 音频 demux 流（独立迭代器；None=无音轨）
        self._audio_eof = False  # 音频流耗尽（与视频 eof 分开）
        self._resampler = None
        self._audio_drop_before_ms = -1  # seek 对齐：早于该 pts 的音频丢弃
        self._audio_ring_head_ms = -1  # 打开补音频后环内最老样本 pts（时钟基线）
        self._pcm_residual = b""  # PCM 对齐残字节（不足 4 字节的样本尾部）
        self._pcm_spill = bytearray()  # 环满暂存区：解码不阻塞、不丢数据
        dump_in = os.environ.get("VP_AUDIO_DUMP_IN")
        self._dump_in = open(dump_in, "wb") if dump_in else None  # 解码端 PCM 转储诊断
        self._position_ms = 0

    # ---- 打开 ---------------------------------------------------------------

    def open(self, path: str) -> bool:
        """打开媒体：缓存源 → 容器 → 元数据 → 首帧（快速开放）。

        关键帧索引：sidecar 命中秒载；未命中**后台线程**构建（独立容器
        句柄，不与播放 worker 抢 IO/对象），构建完成原子回填——打开路径
        不再等全量扫描（需求：首次打开 mkv 冷盘数十秒卡顿；架构本就
        渐进式供给 vqueue/ring 水位，缺失的只是索引阻塞 open）。索引
        就绪前 seek 走容器原生关键帧定位兜底（_apply_seek 已内置）。
        """
        import av as _av  # 局部导入：模块可离线导入（不依赖 av）

        open_fn = self._open_fn or _av.open
        page_cache = PageCache()
        source = CachedSource(path, page_cache)
        container = open_fn(source)
        video_stream = container.streams.video[0]
        # 解码多线程（auto = CPU 核数）：10bit 高分辨率软解单线程吞吐不足
        # 时表现为「画面复杂卡、特写流畅」（实测 Hi10P），多线程后供给
        # 速率大幅提升；H264 解码器支持 frame 级多线程
        try:
            video_stream.codec_context.thread_count = 0
        except Exception:
            logger.debug("解码器线程数设置不支持，保持默认", exc_info=True)
        audio_streams = container.streams.audio
        # 音频独立容器句柄：demux 与视频解耦（包交错顺序不影响供给时序；
        # 共享容器双迭代器会互相吞包——前代实测教训）
        audio_source = audio_container = None
        audio_stream = None
        if audio_streams:
            audio_source = CachedSource(path, PageCache())
            audio_container = open_fn(audio_source)
            audio_stream = audio_container.streams.audio[0]
        # 关键帧索引：sidecar 命中秒载；未命中后台构建（不阻塞开放）
        index = load_cached(path)
        index_source = "cache"
        # 完成信号复位 + 在途构建作废（换片/重开场景；缓存命中与后台构
        # 建共用）：旧构建的代号不再匹配，不会回填/置位到本轮
        self._index_build_gen += 1
        self._index_ready.clear()
        self._index_path = path
        self._index_thread = None
        if index is None:
            index_source = "pending"
            self._start_index_build(path)
            container.seek(0)
        self.fps = stream_fps(video_stream)
        self.duration_ms = media_duration_ms(video_stream, container.duration)
        info = MediaInfo(
            path=path,
            fps=self.fps,
            duration_ms=self.duration_ms,
            has_audio=bool(audio_streams),
            width=video_stream.codec_context.width,
            height=video_stream.codec_context.height,
            keyframes=len(index) if index is not None else 0,
            index_source=index_source,
        )
        self.attach(
            source,
            container,
            video_stream,
            audio_source,
            audio_container,
            audio_stream,
            index,
        )
        self.info = info
        if index is not None:
            # 缓存命中：attach 已在同步路径回填 self.index，置位完成信号
            # （失败-无缓存情形由后台线程在回填/失败后置位）
            self._index_ready.set()
        if index_source == "pending":
            logger.info(
                "媒体已打开（索引后台构建中，seek 暂用容器定位）：%s "
                "(fps=%.3f duration=%dms audio=%s)",
                path,
                self.fps,
                self.duration_ms,
                info.has_audio,
            )
        else:
            logger.info(
                "媒体已打开：%s（fps=%.3f duration=%dms audio=%s keyframes=%d 索引=%s）",
                path,
                self.fps,
                self.duration_ms,
                info.has_audio,
                len(index),
                index_source,
            )
        self._decode_until(0)  # 首帧经信箱上屏（暂停态画面就绪；消费至首帧之后）
        self._prefill_open()
        if self.info is not None:
            self.info.audio_ring_head_ms = self._audio_ring_head_ms
        return True

    # ---- 索引就绪等待（确定性同步点） ------------------------------------------

    def wait_index_ready(self, timeout: float | None = None) -> bool:
        """确定性等待关键帧索引解析完成（取代调用方的轮询时间窗）。

        三条路径均会置位：sidecar 缓存命中（open 内同步就绪）、后台构建
        成功（index 回填后置位，等待方醒来时 index 必已可见）、后台构建
        失败（告警后置位，等待方不悬挂，index 保持 None，seek 走容器
        兜底）。返回 True = 已就绪（含失败终结）；False = 超时。
        """
        return self._index_ready.wait(timeout)

    @property
    def index_thread(self) -> threading.Thread | None:
        """后台索引构建线程句柄（None = 本轮无后台构建；诊断/可选 join）。"""
        return self._index_thread

    def _prefill_open(self) -> None:
        """打开预填充（双流独立 demux）：视频队列填满 + 音频水位拉满。

        音频与视频各自独立 demux 迭代器推进，包的物理交错顺序不再影响
        供给时序（交错劣化文件的根因兼容）；无需单流 demux 时代的
        「补音频穿越视频包 + seek 回补视频队列」三步走——其丢弃窗口
        会在交错劣化/大块交错文件上留下供给空窗并触发断供（实测）。
        """
        budget = 256
        while budget > 0 and not self.eof:
            budget -= 1
            video_done = self._vqueue.depth() >= self._vqueue.maxdepth - 1
            audio_done = self._audio_ready(AUDIO_WATERMARK_MS)
            if video_done and audio_done:
                return
            advanced = False
            if not video_done:
                advanced = self._step_video()
            if not audio_done:
                advanced = self._advance_audio() or advanced
            if not advanced:
                return  # 双流均 EOF

    def _refill_video_only(self, first_pts: int) -> None:
        """视频流继续解码填满视频队列（seek/打开回补用）。

        pts 早于首帧的跳过；音频由独立迭代器管理不受影响。gen 不变：
        本批帧与后续播放帧同代，无陈帧淘汰。
        """
        budget = 64
        while budget > 0:
            budget -= 1
            if self._vqueue.depth() >= self._vqueue.maxdepth - 1:
                return
            if self._vpackets is None:
                return
            try:
                packet = next(self._vpackets)
            except StopIteration:
                return
            if packet.dts is None and packet.pts is None:
                continue
            frames = packet.decode()
            if not frames:
                continue
            ms = frame_time_ms(frames[0])
            if ms < first_pts:
                continue
            self._position_ms = ms
            try:
                self._vqueue.put(VideoFrame(ms, self._convert(frames[0]), self.gen))
            except QueueAborted:
                return

    def _start_index_build(self, path: str) -> None:
        """后台构建关键帧索引（独立容器句柄；完成原子回填 self.index）。

        回填/置位前校验构建代号（换片、同一路径重开、release 均作废旧构建，
        旧结果不误挂到新轮）；daemon 线程：应用退出不阻塞。成功与失败均在
        最终置位 :meth:`wait_index_ready` 的完成信号（失败时 index 保持
        None，seek 走容器兜底）。
        """
        import av  # 局部导入：与 open 同风格（模块可离线导入）

        open_fn = self._open_fn or av.open
        self._index_build_gen += 1
        gen = self._index_build_gen
        self._index_path = path
        self._index_ready.clear()

        def _build() -> None:
            index = None
            try:
                with open_fn(path) as container:
                    index = build_index(container, container.streams.video[0])
                save(path, index)
            except Exception:
                logger.warning("关键帧索引后台构建失败（seek 走容器兜底）", exc_info=True)
            # 先回填再置位：等待方醒来时 index 已可见（成功路径）；失败/
            # 换片（代号不一致）同样置位或跳过，不悬挂、不误挂
            if self._index_build_gen == gen and index is not None:
                self.index = index  # 原子引用替换（GIL）；worker 后续 seek 即用
                logger.info("关键帧索引后台构建完成并回填：%d 个关键帧", len(index))
            if self._index_build_gen == gen:
                self._index_ready.set()

        thread = threading.Thread(target=_build, name="keyframe-index-build", daemon=True)
        self._index_thread = thread
        thread.start()

    def attach(
        self,
        source,
        container,
        video_stream,
        audio_source,
        audio_container,
        audio_stream,
        index,
    ) -> None:
        self.source = source
        self.container = container
        self.video_stream = video_stream
        self.audio_source = audio_source
        self.audio_container = audio_container
        self.audio_stream = audio_stream
        self.index = index
        self.reset_streaming()

    def release(self) -> None:
        """弃用当前媒体（换片）：引用置空交由 GC；worker 内执行安全。

        同时作废在途索引构建（代号递增 + 目标置空）：旧构建完成后既不回填
        self.index 也不置位完成信号；构建线程为 daemon，自行结束后无残留，
        不阻塞弃用路径（如需保留旧索引可先 join :attr:`index_thread`）。
        """
        self.source = self.container = self.video_stream = None
        self.audio_source = self.audio_container = None
        self.audio_stream = self.index = self.info = None
        self._index_build_gen += 1  # 作废在途构建
        self._index_path = None
        self._index_thread = None
        self._index_ready.clear()
        self._vpackets = self._apackets = None
        self._audio_eof = False
        self._resampler = None
        self._pcm_spill.clear()
        self._audio_ring_head_ms = -1
        self.eof = False

    def reset_streaming(self) -> None:
        """seek/open 后重建 demux 流（双容器各自独立迭代器）。"""
        if self.container is None:
            self._vpackets = self._apackets = None
            return
        self._vpackets = self.container.demux(self.video_stream)
        if self.audio_container is not None and self.audio_stream is not None:
            self._apackets = self.audio_container.demux(self.audio_stream)
            self._audio_eof = False
        else:
            self._apackets = None
        self._resampler = None  # 惰性创建（首个音频帧时）

    # ---- seek ----------------------------------------------------------------

    def seek(self, target_ms: int) -> None:
        """异步 seek 核心：索引直跳关键帧 → 逐帧解码到目标 → 重新预填充。

        队列清空（旧帧由渲染侧 gen 检查淘汰，不用 abort——避免 seek 窗
        口内渲染无帧可取的空转与供给空窗）→ 代数号自增 → 目标帧经信
        箱回调立即上屏 → 低水位预填充快速恢复播放。
        """
        if self.container is None:
            self._position_ms = target_ms
            return
        t0 = self._clock_ms()
        self._vqueue.clear()
        self._ring.clear()
        self._pcm_residual = b""  # 旧时序残字节作废
        self._pcm_spill.clear()  # 暂存区同属旧时序
        self._on_audio_flushed()  # 主时钟基准作废（新时序重建）
        entry = None
        if self.index is not None and len(self.index) > 0:
            entry = self.index.lookup_floor_ms(target_ms)
        if entry is not None:
            # backward=True：floor 语义与索引一致，精确落在条目关键帧
            # （backward=False 实测会被 mov demuxer 跳到下一个关键帧）
            self.container.seek(entry.pts_units, stream=self.video_stream, backward=True)
        else:  # 无索引兜底：容器级 backward 关键帧定位
            self.container.seek(int(target_ms) * 1000, backward=True, any_frame=False)
        # 音频容器独立定位（流时基 ticks：1/48000 下 ms×48）； Seek 后由
        # _decode_audio 的 drop_before 容差对齐，供给与视频解耦
        if self.audio_container is not None and self.audio_stream is not None:
            audio_tb = getattr(self.audio_stream, "time_base", None)
            if audio_tb:
                ticks = int(target_ms / 1000.0 / float(audio_tb))
                self.audio_container.seek(ticks, stream=self.audio_stream, backward=True)
            else:
                self.audio_container.seek(int(target_ms) * 1000, backward=True, any_frame=False)
        self.reset_streaming()
        self.gen += 1
        self.eof = False
        reached = self._decode_until(target_ms)
        latency_ms = self._clock_ms() - t0
        logger.debug(
            "seek 落定：target=%dms reached=%dms latency=%.1fms", target_ms, reached, latency_ms
        )
        if self._stats is not None:
            self._stats.record_seek(target_ms, reached, latency_ms)
        self._position_ms = reached
        self._prefill(_SEEK_AUDIO_WATERMARK_MS)  # 低水位快启：目标帧尽快流动

    def _decode_until(self, target_ms: int) -> int:
        """顺序解码丢弃目标之前的视频帧（视频迭代器；音频由独立推进管理）。"""
        self._audio_drop_before_ms = target_ms - AUDIO_ALIGN_TOLERANCE_MS
        while True:
            frame = self._next_video_frame()
            if frame is None:
                self.eof = True
                return self._position_ms
            ms = frame_time_ms(frame)
            if ms < target_ms - 1:  # 半毫秒容差：关键帧起点与目标同帧
                continue
            self._on_display_frame(VideoFrame(ms, self._convert(frame), self.gen))
            return ms

    # ---- 播放推进 / 预填充 ----------------------------------------------------

    def step(self, drop_video: bool = False) -> bool:
        """解码推进一步：音频流推进到水位 + 取下一个视频帧入队。

        音频与视频各自独立 demux 迭代器推进，互不牵制（包交错顺序
        不再影响供给时序）。drop_video=True：视频帧不入队直接丢弃
        （兼容保留；独立 demux 下预填充不再需要丢弃窗口）。返回
        False 表示视频 EOF；队列满时有界等待（abort/stop 可打断）。
        """
        if self.eof:
            return False
        self._pump_pcm()  # 暂存区回灌（环有空位则续写，不阻塞）
        self._advance_audio()
        try:
            frame = self._next_video_frame()
        except QueueAborted:
            return False
        if frame is None:
            self.eof = True
            self._push_eof()
            return False
        ms = frame_time_ms(frame)
        self._position_ms = ms
        if not drop_video:
            try:
                self._vqueue.put(VideoFrame(ms, self._convert(frame), self.gen))
            except QueueAborted:
                return False
            if self._stats is not None:
                self._stats.video_decoded += 1
        return True

    def _push_eof(self) -> None:
        try:
            self._vqueue.put(VideoFrame(-1, None, self.gen))
        except QueueAborted:
            pass

    def _prefill(self, audio_watermark_ms: int | None = AUDIO_WATERMARK_MS) -> None:
        """预填充：视频队列到目标帧数且音频水位到目标。

        ``audio_watermark_ms=None``：只把视频队列填到上限（兼容保留；
        音频由独立迭代器管理，无需丢弃窗口）。总步数预算（budget）
        兜底坏音轨/无音频块场景，绝不无限解码。seek 场景传低水位
        （快启，后台持续补足）。
        """
        target = AUDIO_WATERMARK_MS if audio_watermark_ms is None else audio_watermark_ms
        budget = 256
        while not self.eof and budget > 0:
            budget -= 1
            video_done = self._vqueue.depth() >= self._vqueue.maxdepth - 1
            audio_done = self.audio_stream is None or self._audio_ready(target)
            if video_done and (audio_done or audio_watermark_ms is None):
                return
            advanced = False
            if not video_done:
                advanced = self._step_video()
            if not audio_done:
                advanced = self._advance_audio() or advanced
            if not advanced:
                return  # 双流均 EOF（音频按目标水位已满足时视为完成）

    def _audio_ready(self, watermark_ms: int = AUDIO_WATERMARK_MS) -> bool:
        if self.audio_stream is None:
            return True
        return self._ring.level_ms(AUDIO_RATE, 4) >= watermark_ms

    # ---- 包级处理（音视频独立 demux 流） ---------------------------------------

    def _next_video_frame(self):
        """取下一视频帧（None=EOF）；仅消费视频独立迭代器。"""
        while True:
            if self._vpackets is None:
                return None
            try:
                packet = next(self._vpackets)
            except StopIteration:
                return None
            if packet.dts is None and packet.pts is None:
                continue
            frames = packet.decode()
            if frames:
                return frames[0]

    def _step_video(self) -> bool:
        """视频流推进一步（取下一帧入队）；返回 False 表示视频 EOF。"""
        try:
            frame = self._next_video_frame()
        except QueueAborted:
            return False
        if frame is None:
            self.eof = True
            self._push_eof()
            return False
        ms = frame_time_ms(frame)
        self._position_ms = ms
        try:
            self._vqueue.put(VideoFrame(ms, self._convert(frame), self.gen))
        except QueueAborted:
            return False
        if self._stats is not None:
            self._stats.video_decoded += 1
        return True

    def _advance_audio(self) -> bool:
        """音频流独立推进（水位节流；与视频包物理交错顺序解耦）。

        每次调用把音频迭代器推进到水位满足或流耗尽；满载余量进暂存
        区（_pump_pcm 回灌）。返回是否推进了至少一个包。
        """
        if self._apackets is None or self.audio_stream is None:
            return False
        advanced = False
        while not self._audio_eof:
            if self._audio_ready(AUDIO_WATERMARK_MS):
                return advanced
            try:
                packet = next(self._apackets)
            except StopIteration:
                self._audio_eof = True
                return advanced
            if packet.dts is None and packet.pts is None:
                continue
            self._decode_audio(packet)
            advanced = True
        return advanced

    def _decode_audio(self, packet) -> None:
        """音频包 → 重采样 s16/48k/stereo → 环形缓冲（seek 对齐裁剪）。

        写入以 4 字节（单样本）对齐：resampler 块与环形缓冲部分写入的
        边界都可能切在样本中间，不对齐会造成样本错位的持续杂音——
        尾部残字节累积到下一帧拼接。满载时余量进暂存区（配合 worker
        水位节流，稳态不会触达满载）。
        """
        if self._resampler is None:
            factory = self._resampler_factory
            self._resampler = factory() if factory is not None else _default_resampler()
        for frame in packet.decode():
            frame_ms = frame_time_ms(frame)
            if frame_ms < self._audio_drop_before_ms:
                continue  # seek 对齐：丢弃起点之前的音频
            written_total = 0
            for chunk in self._resampler.resample(frame):
                if not chunk.planes:
                    continue
                raw = _plane_bytes(chunk.planes[0])
                # 有效数据按样本数截取：plane.buffer_size 是分配大小（含
                # 128B 对齐 padding）——padding 尾巴混入 PCM 流即周期性
                # 爆音（咔嗒），安静段尤为明显（实测 8320 vs 8192）
                samples = getattr(chunk, "samples", None)
                if samples and samples * 4 < len(raw):
                    raw = raw[: samples * 4]  # stereo × s16
                if self._dump_in:
                    self._dump_in.write(raw)
                buf = self._pcm_residual + raw
                usable = len(buf) - len(buf) % 4
                data, self._pcm_residual = buf[:usable], buf[usable:]
                while data:
                    written = self._ring.write(data)
                    written_total += written
                    if written >= len(data):
                        break
                    if written == 0:
                        # 环满：剩余 PCM 进暂存区（不丢、不阻塞解码；
                        # step/_pump_pcm 在环有空位时回灌）——弃置会造成
                        # 波形断裂（咔嗒），阻塞会造成帧流落后（冻结）
                        self._pcm_spill += data
                        break
                    data = data[written:]
            if written_total > 0:
                if self._audio_ring_head_ms < 0:
                    self._audio_ring_head_ms = frame_ms  # 环内最老样本（时钟基线）
                self._on_audio_written(frame_ms, written_total)

    def _pump_pcm(self) -> None:
        """暂存 PCM 回灌环形缓冲（有空间即续写；非阻塞）。"""
        if self._pcm_spill:
            written = self._ring.write(bytes(self._pcm_spill))
            if written:
                del self._pcm_spill[:written]

    @property
    def position_ms(self) -> int:
        return self._position_ms


class DecoderWorker(threading.Thread):
    """解码线程：消费 open/seek/命令请求，持续预填充双缓冲。"""

    def __init__(self, *, vqueue, ring, stats=None, **hooks) -> None:
        super().__init__(name="video-cut-decoder", daemon=True)
        self._vqueue = vqueue
        self._ring = ring
        self._stats = stats
        self._hooks = hooks
        self._cond = threading.Condition()
        self._open_request: str | None = None
        self._latch = SeekLatch()
        self._command: str | None = None
        self._stop_flag = False
        self._playing = False
        self.ctx: DecodeContext | None = None

    # ---- 主线程 API -----------------------------------------------------------

    def request_open(self, path: str) -> None:
        with self._cond:
            self._open_request = path
            self._cond.notify_all()

    def request_seek(self, target_ms: int) -> None:
        self._latch.request(target_ms)
        with self._cond:
            self._cond.notify_all()

    def request_command(self, command: str) -> None:
        with self._cond:
            self._command = command
            self._cond.notify_all()

    def set_playing(self, playing: bool) -> None:
        self._playing = playing

    def stop(self) -> None:
        self._stop_flag = True
        self._vqueue.abort()
        with self._cond:
            self._cond.notify_all()

    @property
    def playing(self) -> bool:
        return self._playing

    # ---- 线程主体 ---------------------------------------------------------------

    def run(self) -> None:  # pragma: no cover - 线程编排（组件均可离线驱动）
        try:
            while not self._stop_flag:
                if self._drain_requests():
                    continue
                if self.ctx is not None and self._playing and not self.ctx.eof:
                    # 无音频水位等待：音频超前时 PCM 进暂存区（_pump_pcm 回
                    # 灌），解码速率由视频队列上限（渲染消费）自然约束——
                    # 「整步等待」会使 worker 有效速率跌至 ~0.1x（水位超出
                    # 量需被整段消费后才能再走一步），帧流落后时钟导致
                    # 渲染批量丢帧、画面冻结而声音继续
                    self.ctx.step()
                    continue
                with self._cond:
                    self._cond.wait(timeout=0.05)
        except Exception:  # pragma: no cover - worker 兜底隔离
            logger.warning("解码线程异常退出", exc_info=True)

    def _drain_requests(self) -> bool:
        """处理挂起请求（返回 True 表示做了事，立即再轮询）。"""
        if self._stop_flag:
            return False
        path, self._open_request = self._open_request, None
        if path is not None:
            self._do_open(path)
            return True
        target = self._latch.pop()
        if target is not None:
            if self.ctx is not None:
                self.ctx.seek(target)
            return True
        command, self._command = self._command, None
        if command == PLAY:
            self._playing = True
            return True
        if command == PAUSE:
            self._playing = False
            return True
        return False

    def _do_open(self, path: str) -> None:
        old, self.ctx = self.ctx, None
        if old is not None:
            old.release()
        self._vqueue.clear()  # 旧帧由渲染侧 gen 检查淘汰（全局代数号不重置，无撞车）
        self._ring.clear()
        if self._hooks.get("on_audio_flushed") is not None:
            self._hooks["on_audio_flushed"]()  # 旧音频时序作废（时钟基准重建）
        # worker 级回调（on_open_failed/on_opened）不传入 ctx：仅线程编排层消费
        ctx_hook_keys = (
            "open_fn",
            "resampler_factory",
            "convert_frame",
            "on_display_frame",
            "on_audio_written",
            "on_audio_flushed",
            "clock_ms",
        )
        ctx = DecodeContext(
            vqueue=self._vqueue,
            ring=self._ring,
            stats=self._stats,
            **{k: v for k, v in self._hooks.items() if k in ctx_hook_keys},
        )
        self.ctx = (
            ctx  # 提前挂载：渲染 gen provider 立即有效（否则 open 窗口期返回 -1，预填充全被判陈帧）
        )
        try:
            ctx.open(path)
        except Exception as exc:
            logger.warning("打开媒体失败：%s（%s）", path, exc)
            self.ctx = None
            if self._hooks.get("on_open_failed") is not None:
                self._hooks["on_open_failed"](f"{path}: {exc}")
            return
        self._playing = False
        if self._hooks.get("on_opened") is not None:
            self._hooks["on_opened"](ctx.info)


def _default_resampler():
    import av

    return av.AudioResampler(format=AUDIO_SAMPLE_FORMAT, layout=AUDIO_LAYOUT, rate=AUDIO_RATE)


def _plane_bytes(plane) -> bytes:
    """解码平面缓冲 → bytes（av 19 的 Plane 无 to_bytes，经指针拷贝）。"""
    import ctypes

    return ctypes.string_at(plane.buffer_ptr, plane.buffer_size)
