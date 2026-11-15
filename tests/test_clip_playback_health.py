"""播放管线健康回归（离线线程驱动；不开真实 SDL 设备/窗口）。

回归背景：导出产物包交错劣化（demux 音频滞后 >1s）曾触发连锁——
起播断供 → 音频时钟基准失效 → 渲染回退墙钟飞奔弃帧（画面静止、
暂停才上屏一帧）→ 环满 PCM 入暂存（音频周期性断续）。

本测试以良序合成媒体驱动真实 DecoderWorker / AudioClock / 节拍判定
（sync_clock 纯函数），按真实架构模拟 SDL 音频线程与渲染线程，断言：

- presented 随播放持续增长；
- dropped / 完全断供 / 时钟重跳不异常累积。
"""

import threading
import time

from renpy_overlay.video.clip.player.audio_output import AudioClock
from renpy_overlay.video.clip.player.decoder import (
    AUDIO_CAPACITY_MS,
    PAUSE,
    PLAY,
    DecoderWorker,
)
from renpy_overlay.video.clip.player.queues import AudioRingBuffer, BoundedFrameQueue
from renpy_overlay.video.clip.player.stats import Stats
from renpy_overlay.video.clip.player.sync_clock import (
    pace_wait_ms,
    renderer_clock_ms,
    should_drop,
)

RATE = 48_000
FRAME_SIZE = 4  # s16 × stereo
CALLBACK_BYTES = 1024 * FRAME_SIZE  # ≈21.3ms（与 SDL 默认一致）
CALLBACK_PERIOD_S = CALLBACK_BYTES / (RATE * FRAME_SIZE)  # 4096/192000 = 21.3ms
FPS = 30
SECONDS = 4


def _make_media(tmp_path) -> str:
    """合成 4s / 30fps / 320x180 + 48kHz 立体声的良序 mp4。"""
    import av

    path = tmp_path / "health.mp4"
    container = av.open(str(path), "w")
    v = container.add_stream("libx264", rate=FPS)
    v.width = 320
    v.height = 180
    v.pix_fmt = "yuv420p"
    a = container.add_stream("aac", rate=RATE)
    a.layout = "stereo"
    samples_per_frame = RATE // FPS
    for _ in range(FPS * SECONDS):
        for packet in v.encode(av.VideoFrame(320, 180, "yuv420p")):
            container.mux(packet)
        frame = av.AudioFrame(format="fltp", layout="stereo", samples=samples_per_frame)
        frame.sample_rate = RATE
        for plane in frame.planes:
            plane.update(bytes(4 * samples_per_frame))
        for packet in a.encode(frame):
            container.mux(packet)
    for packet in v.encode(None):
        container.mux(packet)
    for packet in a.encode(None):
        container.mux(packet)
    container.close()
    return str(path)


class _FakeAudio:
    """模拟 SDL 音频设备线程：恒速消费 + 真实 AudioClock 计量。"""

    def __init__(self, ring) -> None:
        self.ring = ring
        self.clock = AudioClock(RATE, FRAME_SIZE)
        self.paused = True
        self.underruns = 0

    def loop(self, stop: threading.Event) -> None:
        while not stop.is_set():
            if not self.paused:
                data = self.ring.read(CALLBACK_BYTES)
                n = len(data)
                if n < CALLBACK_BYTES:
                    self.underruns += 1
                if n > 0:
                    self.clock.on_read(n)
                if n == 0:
                    self.clock.on_underrun()
            time.sleep(CALLBACK_PERIOD_S)


def test_playback_metrics_stay_healthy(tmp_path):
    """播放良序媒体：presented 持续增长，断供/重跳/弃帧不异常累积。"""
    path = _make_media(tmp_path)
    stats = Stats()
    vqueue = BoundedFrameQueue(8)
    ring = AudioRingBuffer(int(AUDIO_CAPACITY_MS * FRAME_SIZE * RATE / 1000))
    audio = _FakeAudio(ring)
    state = {
        "name": "stopped",
        "vqueue": vqueue,
        "audio": audio,
        "last_pts": None,
        "last_wall": 0.0,
        "play_pts": 0,
        "play_wall": 0.0,
        "presented": 0,
        "dropped": 0,
        "stop": False,
    }

    worker = DecoderWorker(
        vqueue=vqueue,
        ring=ring,
        stats=stats,
        on_display_frame=lambda frame: None,
        on_audio_written=lambda pts_ms, n: audio.clock.on_write(pts_ms, n),
        on_audio_flushed=audio.clock.on_flush,
    )
    worker.start()

    # 打开（等待预填充回填时钟基线，同 engine._on_worker_opened 时点）
    worker.request_open(path)
    deadline = time.monotonic() + 30
    while (
        worker.ctx is None
        or worker.ctx.info is None
        or worker.ctx.info.audio_ring_head_ms < 0
    ):
        assert time.monotonic() < deadline, "open 超时"
        time.sleep(0.05)
    audio.clock.on_write(worker.ctx.info.audio_ring_head_ms, ring.level_bytes())

    def render() -> None:
        """模拟渲染线程：真实节拍判定（到期上屏 / 落后丢弃）。"""
        presented = dropped = 0
        deadline = time.monotonic() + 10
        while not state["stop"] and time.monotonic() < deadline:
            if state["name"] != "playing":
                time.sleep(0.02)
                continue
            frame = vqueue.get(timeout_s=0.05)
            if frame is None:
                continue
            if frame.pts_ms == -1:  # EOF 哨兵
                break
            entered = time.monotonic() * 1000
            while not state["stop"]:
                clock = renderer_clock_ms(
                    audio.clock.clock_ms(),
                    state["last_pts"],
                    state["last_wall"],
                    state["play_pts"],
                    state["play_wall"],
                    time.monotonic() * 1000,
                )
                wait = pace_wait_ms(frame.pts_ms, clock)
                if wait <= 0:
                    break
                if time.monotonic() * 1000 - entered > 5000:  # 超时逃逸（同 PACE_MAX_WAIT_S）
                    dropped += 1
                    break
                time.sleep(min(wait, 50) / 1000.0)
            clock = renderer_clock_ms(
                audio.clock.clock_ms(),
                state["last_pts"],
                state["last_wall"],
                state["play_pts"],
                state["play_wall"],
                time.monotonic() * 1000,
            )
            if should_drop(frame.pts_ms, clock):
                dropped += 1
                continue
            presented += 1
            state["last_pts"] = frame.pts_ms
            state["last_wall"] = time.monotonic() * 1000
        state["presented"] = presented
        state["dropped"] = dropped

    stop_event = threading.Event()
    th_audio = threading.Thread(target=audio.loop, args=(stop_event,), daemon=True)
    th_render = threading.Thread(target=render, daemon=True)
    th_audio.start()
    th_render.start()

    time.sleep(0.5)  # 暂停观察期（同真实打开即暂停）
    worker.request_command(PLAY)
    audio.paused = False
    state["name"] = "playing"
    state["play_wall"] = time.monotonic() * 1000

    time.sleep(2.2)  # 播放观察窗（覆盖预填充衔接段）
    state["stop"] = True
    state["name"] = "stopped"
    worker.request_command(PAUSE)
    worker.stop()
    vqueue.abort()
    stop_event.set()
    th_audio.join(timeout=3)
    th_render.join(timeout=3)

    assert state["presented"] >= 30, (
        f"presented={state['presented']}：画面未随播放推进（弃帧/供给异常）"
    )
    assert state["dropped"] <= 15, f"dropped={state['dropped']}：持续弃帧（时钟超前）"
    assert audio.underruns == 0, f"underruns={audio.underruns}：音频断供"
    assert audio.clock.reset_count() <= 1, (
        f"resets={audio.clock.reset_count()}：时钟基准反复重跳"
    )
