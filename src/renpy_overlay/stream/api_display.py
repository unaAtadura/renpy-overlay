"""并发 API 结果的显示出口：真实宿主走上屏队列，离线 stub 回退直接上屏。

各 flow Mixin 不直接依赖 :class:`~renpy_overlay.stream.host_core.StreamOverlayCore`
的队列实现（离线测试的 stub 宿主只提供 ``_display_text``）；本模块统一
分发：宿主有队列方法时按其规则入队，没有时退回旧行为，保证既有单测与
小型 stub 不被并发改造破坏。
"""

from __future__ import annotations

from .api_lanes import LaneTicket


def _seq(ticket: LaneTicket | int) -> int:
    return ticket.seq if isinstance(ticket, LaneTicket) else int(ticket)


def display_api_text(
    host,
    lane: str,
    ticket: LaneTicket | int,
    epoch: int,
    text: str,
    title: str | None = None,
    *,
    content_coupled: bool = True,
) -> bool:
    """API 文本结果上屏；返回 False 表示空文本或内容世代过期被丢弃。"""
    if not text:
        return False
    enqueue = getattr(host, "_enqueue_api_text", None)
    if enqueue is None:
        display = getattr(host, "_display_text", None)
        if display is None:
            return False
        display(text)
        if title:
            host._update_title(title)
        return True
    return bool(enqueue(lane, ticket, epoch, text, title, content_coupled=content_coupled))


def display_api_segments(
    host,
    lane: str,
    ticket: LaneTicket | int,
    epoch: int,
    segments,
    title: str | None = None,
) -> bool:
    """API 带色块分段结果上屏；返回 False 表示空分段或世代过期。"""
    if not segments:
        return False
    enqueue = getattr(host, "_enqueue_api_segments", None)
    if enqueue is None:
        display = getattr(host, "_display_segmented", None)
        if display is None:
            return False
        display(segments)
        if title:
            host._update_title(title)
        return True
    return bool(enqueue(lane, ticket, epoch, segments, title))


def feed_api_stream(
    host,
    lane: str,
    ticket: LaneTicket | int,
    epoch: int,
    text: str,
) -> None:
    """流式增量：真实宿主经上屏队列；stub 直接喂正文（旧行为）。"""
    if not text:
        return
    feed = getattr(host, "_feed_api_stream", None)
    if feed is None:
        body = getattr(host, "_body_window", None)
        if body is None:
            return
        seq = _seq(ticket)
        if getattr(host, "_stream_seq", None) != seq:
            host._stream_seq = seq
            body.begin_stream()
        body.feed_text(text)
        return
    feed(lane, ticket, epoch, text)


def finish_api_stream(
    host,
    lane: str,
    ticket: LaneTicket | int,
    text: str,
    title: str | None = None,
) -> bool:
    """流结束：真实宿主按队列状态更新标题；stub 整段上屏。"""
    finish = getattr(host, "_finish_api_stream", None)
    if finish is None:
        display = getattr(host, "_display_text", None)
        if display is None:
            return False
        display(text)
        if title:
            host._update_title(title)
        return True
    finish(lane, ticket, text, title)
    return True


def fail_api_stream(
    host,
    lane: str,
    ticket: LaneTicket | int,
    title: str = "翻译失败",
) -> None:
    """流失败：真实宿主释放/丢弃并更新标题；stub 只更新标题。"""
    fail = getattr(host, "_fail_api_stream", None)
    if fail is None:
        update = getattr(host, "_update_title", None)
        if update is not None:
            update(title)
        return
    fail(lane, ticket, title)
