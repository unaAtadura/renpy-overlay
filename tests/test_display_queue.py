"""上屏仲裁队列（stream/display_queue）的离线单元测试。"""

from __future__ import annotations

from renpy_overlay.stream.display_queue import DisplayFrame, DisplayQueue


class _Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _queue(hold: float = 1.0) -> tuple[DisplayQueue, _Clock]:
    clock = _Clock()
    return DisplayQueue(hold, clock=clock), clock


def test_same_lane_keeps_latest_ticket():
    queue, _clock = _queue(hold=0.0)
    queue.enqueue(DisplayFrame("translate", 1, text="旧"))
    queue.enqueue(DisplayFrame("translate", 2, text="新"))
    assert queue.pending_count == 1
    frame = queue.pop_ready(100.0, typing=False, reviewing=False)
    assert frame is not None and frame.text == "新"


def test_late_old_ticket_is_ignored():
    queue, _clock = _queue(hold=0.0)
    queue.enqueue(DisplayFrame("translate", 2, text="新"))
    assert queue.enqueue(DisplayFrame("translate", 1, text="旧")) is False
    frame = queue.pop_ready(100.0, typing=False, reviewing=False)
    assert frame is not None and frame.ticket == 2


def test_cross_lane_fifo():
    queue, clock = _queue(hold=1.0)
    queue.enqueue(DisplayFrame("translate", 1, text="一"))
    queue.enqueue(DisplayFrame("chat", 1, text="二"))
    first = queue.pop_ready(clock(), typing=False, reviewing=False)
    assert first is not None and first.lane == "translate"
    assert queue.pop_ready(clock(), typing=False, reviewing=False) is None, "停留门"
    clock.advance(1.0)
    second = queue.pop_ready(clock(), typing=False, reviewing=False)
    assert second is not None and second.lane == "chat"


def test_typing_and_reviewing_defer_until_ready():
    queue, clock = _queue(hold=0.0)
    queue.enqueue(DisplayFrame("translate", 1, text="译文"))
    assert queue.pop_ready(clock(), typing=True, reviewing=False) is None
    assert queue.pop_ready(clock(), typing=False, reviewing=True) is None
    assert queue.pop_ready(clock(), typing=False, reviewing=False) is not None


def test_hidden_or_suppressed_window_does_not_consume():
    queue, clock = _queue(hold=0.0)
    queue.enqueue(DisplayFrame("translate", 1, text="译文"))
    assert queue.pop_ready(clock(), typing=False, reviewing=False, visible=False) is None
    assert queue.pop_ready(clock(), typing=False, reviewing=False, suppressed=True) is None
    assert queue.pending_count == 1


def test_epoch_drop_removes_content_coupled_frames():
    queue, clock = _queue(hold=0.0)
    queue.enqueue(DisplayFrame("translate", 1, epoch=1, text="旧世代"))
    queue.enqueue(DisplayFrame("song", 1, epoch=1, text="识曲", content_coupled=False))
    queue.drop_epoch_before(2)
    assert queue.queued_ticket("translate") is None
    assert queue.queued_ticket("song") == 1
    frame = queue.pop_ready(clock(), typing=False, reviewing=False)
    assert frame is not None and frame.lane == "song"


def test_stream_buffers_until_granted_then_returns_chunks():
    queue, clock = _queue(hold=0.0)
    queue.enqueue(DisplayFrame("screenshot", 1, text="截图结果"))

    assert queue.feed_stream("translate", 1, "第一段", epoch=1) is None
    assert queue.feed_stream("translate", 1, "第二段", epoch=1) is None
    assert queue.queued_ticket("translate") == 1

    first = queue.pop_ready(clock(), typing=False, reviewing=False)
    assert first is not None and first.lane == "screenshot"
    clock.advance(0.0)
    granted = queue.pop_ready(clock(), typing=False, reviewing=False)
    assert granted is not None and granted.stream is True
    assert granted.text == "第一段第二段"
    assert queue.owner == ("translate", 1)

    # 获得所有权后逐块直出
    assert queue.feed_stream("translate", 1, "第三段", epoch=1) == "第三段"
    assert queue.finish_stream("translate", 1, "第一段第二段第三段", title="翻译完成") is True
    assert queue.owner is None


def test_finish_stream_without_ownership_becomes_plain_frame():
    queue, clock = _queue(hold=0.0)
    queue.feed_stream("translate", 1, "部分", epoch=1)
    assert queue.finish_stream("translate", 1, "完整译文", title="翻译完成") is False
    frame = queue.pop_ready(clock(), typing=False, reviewing=False)
    assert frame is not None and frame.stream is False
    assert frame.text == "完整译文"
    assert frame.title == "翻译完成"


def test_finish_stream_without_any_chunk_creates_frame():
    queue, clock = _queue(hold=0.0)
    assert queue.finish_stream("translate", 1, "整段译文", title="翻译完成") is False
    frame = queue.pop_ready(clock(), typing=False, reviewing=False)
    assert frame is not None and frame.text == "整段译文"


def test_abort_stream_and_cancel_lane():
    queue, clock = _queue(hold=0.0)
    queue.feed_stream("translate", 1, "增量", epoch=1)
    queue.abort_stream("translate", 1)
    assert queue.queued_ticket("translate") is None

    queue.enqueue(DisplayFrame("chat", 1, text="回复"))
    queue.cancel_lane("chat")
    assert queue.queued_ticket("chat") is None


def test_cancel_all_streams_keeps_plain_frames():
    queue, _clock = _queue(hold=0.0)
    queue.feed_stream("translate", 1, "增量", epoch=1)
    queue.enqueue(DisplayFrame("chat", 1, text="回复"))
    queue.cancel_all_streams()
    assert queue.queued_ticket("translate") is None
    assert queue.queued_ticket("chat") == 1


def test_mark_live_render_resets_hold_gate():
    queue, clock = _queue(hold=2.0)
    queue.enqueue(DisplayFrame("translate", 1, text="译文"))
    queue.mark_live_render()
    assert queue.pop_ready(clock(), typing=False, reviewing=False) is None
    clock.advance(2.0)
    assert queue.pop_ready(clock(), typing=False, reviewing=False) is not None


def test_clear_drops_everything():
    queue, _clock = _queue(hold=0.0)
    queue.feed_stream("translate", 1, "增量", epoch=1)
    queue.enqueue(DisplayFrame("chat", 1, text="回复"))
    queue.clear()
    assert queue.is_empty
