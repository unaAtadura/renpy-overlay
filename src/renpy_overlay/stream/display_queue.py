"""正文窗上屏仲裁队列：并发 API 结果的有序、可读、可作废呈现。

替代全局 API 互斥的“防刷屏”部分：API 可以并发返回，但正文窗同一时刻
只呈现一份内容。队列规则（feat/api-concurrency）：

1. 同域合并：同一 ``lane`` 的待显示帧只保留最新 ``ticket``；
2. 跨域 FIFO：不同 ``lane`` 按入队顺序依次上屏；
3. 最短停留：上一帧渲染后至少停留 ``hold_seconds`` 才允许下一帧；
4. 未打完不覆盖：正文窗仍有打字机待显示字符时延后；
5. 用户回看不覆盖：正文窗滚轮回看（非 follow）时延后；
6. 窗口隐藏/抓屏抑制期间不消费；
7. 流式声明：文本翻译增量先缓存在帧内，获得正文所有权后一次性补显，
   之后逐块直出；流结束释放所有权并开始停留计时；
8. 内容世代作废：``content_coupled`` 帧的 ``epoch`` 低于当前世代时丢弃；
9. live 抢占：新游戏文本由宿主调用 :meth:`mark_live_render` 并清空旧帧。

纯逻辑模块，时间源可注入，便于离线测试（tests/test_display_queue.py）。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

#: 待显示帧上限（lane 数量有限，仅防御性截断）
DEFAULT_MAX_FRAMES = 16


@dataclass(slots=True)
class DisplayFrame:
    """一帧待上屏内容（文本或带色块分段）。"""

    lane: str
    ticket: int
    epoch: int = 0
    text: str = ""
    segments: list = field(default_factory=list)
    title: str | None = None
    content_coupled: bool = True
    stream: bool = False


class DisplayQueue:
    """单正文窗的上屏队列（仅 Qt 主线程使用，无内部锁）。"""

    def __init__(
        self,
        hold_seconds: float = 1.2,
        *,
        clock: Callable[[], float] = time.monotonic,
        max_frames: int = DEFAULT_MAX_FRAMES,
    ) -> None:
        self._hold = max(0.0, float(hold_seconds))
        self._clock = clock
        self._max_frames = max(1, int(max_frames))
        self._frames: dict[str, DisplayFrame] = {}
        self._order: list[str] = []
        self._owner: tuple[str, int] | None = None
        self._owner_epoch = 0
        self._last_render_at = 0.0

    # ---- 配置 ---------------------------------------------------------------

    @property
    def hold_seconds(self) -> float:
        return self._hold

    def set_hold(self, seconds: float) -> None:
        """热重载上屏停留秒数（设置窗口确定后即时生效）。"""
        self._hold = max(0.0, float(seconds))

    # ---- 入队 ---------------------------------------------------------------

    def enqueue(self, frame: DisplayFrame) -> bool:
        """非流式帧入队；同域只保留最新 ticket，返回是否被接收。"""
        existing = self._frames.get(frame.lane)
        if existing is not None and existing.ticket > frame.ticket:
            return False  # 迟到的旧结果：同域已有更新帧
        if existing is not None:
            self._order.remove(frame.lane)
        self._frames[frame.lane] = frame
        self._order.append(frame.lane)
        self._trim_locked()
        return True

    def feed_stream(
        self,
        lane: str,
        ticket: int,
        text: str,
        *,
        epoch: int = 0,
        content_coupled: bool = True,
    ) -> str | None:
        """流式增量入口：拥有正文时返回需立即显示的文本，否则缓存并返回 None。

        首次调用（无在途帧）会创建 stream 帧；帧获得正文所有权由
        :meth:`pop_ready` 完成，宿主据返回值一次性补显缓存内容。
        """
        if self._owner is not None:
            if self._owner == (lane, ticket):
                return text
            # 其他流占用正文：本流先缓存，等待轮次
        existing = self._frames.get(lane)
        if existing is not None and existing.ticket > ticket:
            return None  # 同域已有更新请求：旧流增量作废
        if existing is None or existing.ticket != ticket:
            if existing is not None:
                self._order.remove(lane)
            self._frames[lane] = DisplayFrame(
                lane=lane,
                ticket=ticket,
                epoch=epoch,
                text=text,
                content_coupled=content_coupled,
                stream=True,
            )
            self._order.append(lane)
            self._trim_locked()
            return None
        existing.stream = True
        existing.text += text
        return None

    # ---- 流结束 / 中止 -------------------------------------------------------

    def finish_stream(
        self,
        lane: str,
        ticket: int,
        text: str,
        title: str | None = None,
    ) -> bool:
        """结束流：返回 True=该流正在显示（宿主可立即更新终态标题）。

        未获得正文所有权的流帧转为普通整段帧（保留队列位置），由后续
        :meth:`pop_ready` 一次性上屏；无帧时补建一帧，避免全空结果丢失。
        """
        if self._owner == (lane, ticket):
            self._owner = None
            self._owner_epoch = 0
            self._last_render_at = self._clock()
            return True
        existing = self._frames.get(lane)
        if existing is not None and existing.ticket > ticket:
            return False  # 已被同域更新请求取代
        if existing is not None and existing.ticket == ticket:
            existing.stream = False
            existing.text = text
            existing.title = title
            return False
        if not text and title is None:
            return False
        self.enqueue(DisplayFrame(lane=lane, ticket=ticket, text=text, title=title))
        return False

    def abort_stream(self, lane: str, ticket: int) -> None:
        """作废一条流（双击/新请求/退出）：释放所有权并丢弃同 ticket 待显示帧。"""
        if self._owner == (lane, ticket):
            self._owner = None
            self._owner_epoch = 0
            self._last_render_at = self._clock()
        existing = self._frames.get(lane)
        if existing is not None and existing.ticket == ticket:
            self._remove_locked(lane)

    def cancel_lane(self, lane: str) -> None:
        """丢弃某域待显示帧；若该域正占用正文则释放（用户主动打断）。"""
        if self._owner is not None and self._owner[0] == lane:
            self._owner = None
            self._owner_epoch = 0
            self._last_render_at = self._clock()
        self._remove_locked(lane)

    def cancel_all_streams(self) -> None:
        """丢弃所有流帧并释放流所有权（live 内容抢占时调用）。"""
        if self._owner is not None:
            self._owner = None
            self._owner_epoch = 0
        for lane in list(self._order):
            frame = self._frames.get(lane)
            if frame is not None and frame.stream:
                self._remove_locked(lane)

    def drop_epoch_before(self, epoch: int) -> None:
        """丢弃内容世代过期的帧；流所有权同样按世代作废。"""
        if self._owner is not None and self._owner_epoch < epoch:
            self._owner = None
            self._owner_epoch = 0
        for lane in list(self._order):
            frame = self._frames.get(lane)
            if frame is not None and frame.content_coupled and frame.epoch < epoch:
                self._remove_locked(lane)

    def mark_live_render(self) -> None:
        """记录一次 live（游戏原文/选项/提示）上屏，作为后续停留计时起点。"""
        self._last_render_at = self._clock()

    # ---- 出队 ---------------------------------------------------------------

    def pop_ready(
        self,
        now: float,
        *,
        typing: bool,
        reviewing: bool,
        visible: bool = True,
        suppressed: bool = False,
    ) -> DisplayFrame | None:
        """取出下一帧（若有）；不满足可读条件时返回 None。

        ``typing``：正文窗仍有待显示字符；``reviewing``：用户滚轮回看；
        ``visible``/``suppressed``：窗口隐藏或抓屏抑制期间不消费。
        """
        if self._owner is not None:
            return None
        if not self._order:
            return None
        if typing or reviewing or not visible or suppressed:
            return None
        if now - self._last_render_at < self._hold:
            return None
        while self._order:
            lane = self._order.pop(0)
            frame = self._frames.pop(lane, None)
            if frame is None:
                continue
            if frame.stream:
                self._owner = (lane, frame.ticket)
                self._owner_epoch = frame.epoch
            self._last_render_at = now
            return frame
        return None

    # ---- 查询 ---------------------------------------------------------------

    @property
    def owner(self) -> tuple[str, int] | None:
        return self._owner

    def is_owner(self, lane: str, ticket: int) -> bool:
        return self._owner == (lane, ticket)

    def queued_ticket(self, lane: str) -> int | None:
        frame = self._frames.get(lane)
        return None if frame is None else frame.ticket

    @property
    def pending_count(self) -> int:
        return len(self._order)

    @property
    def is_empty(self) -> bool:
        return not self._order and self._owner is None

    def clear(self) -> None:
        """清空全部待显示帧与流所有权（退出/live 抢占）。"""
        self._frames.clear()
        self._order.clear()
        self._owner = None
        self._owner_epoch = 0
        self._last_render_at = 0.0

    # ---- 内部 ---------------------------------------------------------------

    def _remove_locked(self, lane: str) -> None:
        if lane in self._frames:
            self._frames.pop(lane, None)
            try:
                self._order.remove(lane)
            except ValueError:
                pass

    def _trim_locked(self) -> None:
        while len(self._order) > self._max_frames:
            self._remove_locked(self._order[0])
