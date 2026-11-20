"""并发 API 改造的宿主级离线验证：域通道 + 上屏队列协同。

不构造真实 QWidget/网络：正文窗与配置用 stub，直接调用
``StreamOverlayCore`` 的域通道/上屏辅助方法，验证：

- 不同功能域可同时在途，同域仍单飞；
- 上屏队列按域有序、停留门/打字/回看/隐藏时延后；
- 内容世代推进使旧 API 帧作废；
- 流式翻译先缓存、获准后补显，live 内容抢占清空队列。
"""

from __future__ import annotations

from types import SimpleNamespace

from renpy_overlay.stream.api_lanes import (
    DOMAIN_CHAT,
    DOMAIN_REMOTE_AUTO,
    DOMAIN_SCREENSHOT,
    DOMAIN_SONG,
    DOMAIN_TRANSLATE,
    ApiLaneRegistry,
    LaneTicket,
)
from renpy_overlay.stream.display_queue import DisplayQueue
from renpy_overlay.stream.host_core import StreamOverlayCore


class _FakeBody:
    """正文窗替身：记录清屏/文本/分段与就绪状态。"""

    def __init__(self) -> None:
        self.typing = False
        self.following = True
        self.clears = 0
        self.text = ""
        self.segments: list = []

    @property
    def is_typing(self) -> bool:
        return self.typing

    @property
    def is_following(self) -> bool:
        return self.following

    def begin_stream(self) -> None:
        self.clears += 1
        self.text = ""
        self.segments = []

    def feed_text(self, text: str) -> None:
        self.text += text

    def feed_segments(self, segments) -> None:
        self.segments.extend(segments)


class _Host(StreamOverlayCore):
    """最小宿主：不调用 __init__，仅装配并发改造依赖的状态。"""

    def __init__(self) -> None:
        self._closed = False
        self._lanes = ApiLaneRegistry(capacities={DOMAIN_REMOTE_AUTO: 2})
        self._lane_stops: dict = {}
        self._display_queue = DisplayQueue(0.0, clock=lambda: 0.0)
        self._content_epoch = 0
        self._stream_seq = 0
        self._visible = True
        self._screenshot_suppress = False
        self._body_window = _FakeBody()
        self._config = SimpleNamespace(display_hold_seconds=0.0)
        self._asr_rt = SimpleNamespace(enabled=False)
        self.titles: list[str] = []

    def _update_title(self, text: str) -> None:
        self.titles.append(text)


def test_domains_run_concurrently_but_same_domain_is_single_flight():
    host = _Host()
    assert host._start_lane(DOMAIN_TRANSLATE) is not None
    assert host._start_lane(DOMAIN_SCREENSHOT) is not None
    assert host._start_lane(DOMAIN_CHAT) is not None
    assert host._start_lane(DOMAIN_SONG) is not None
    assert host._start_lane(DOMAIN_REMOTE_AUTO) is not None
    assert host._start_lane(DOMAIN_REMOTE_AUTO) is not None
    assert host._start_lane(DOMAIN_TRANSLATE) is None, "同域单飞"
    assert host._start_lane(DOMAIN_REMOTE_AUTO) is None, "自动化域容量 2 已满"


def test_api_frames_are_queued_in_domain_order():
    host = _Host()
    host._enqueue_api_text(
        DOMAIN_SCREENSHOT, LaneTicket(DOMAIN_SCREENSHOT, 1), 0, "截图\n", "翻译完成"
    )
    host._enqueue_api_text(DOMAIN_CHAT, LaneTicket(DOMAIN_CHAT, 1), 0, "回复\n", "发送成功")
    host._pump_display_queue()
    assert host._body_window.text == "截图\n"
    assert host.titles[-1] == "翻译完成"
    host._pump_display_queue()
    assert host._body_window.text == "回复\n"
    assert host.titles[-1] == "发送成功"


def test_typing_reviewing_and_hidden_defer_display():
    host = _Host()
    host._enqueue_api_text(DOMAIN_CHAT, LaneTicket(DOMAIN_CHAT, 1), 0, "回复\n", None)

    host._body_window.typing = True
    host._pump_display_queue()
    assert host._body_window.text == ""

    host._body_window.typing = False
    host._body_window.following = False
    host._pump_display_queue()
    assert host._body_window.text == ""

    host._body_window.following = True
    host._visible = False
    host._pump_display_queue()
    assert host._body_window.text == ""

    host._visible = True
    host._pump_display_queue()
    assert host._body_window.text == "回复\n"


def test_content_epoch_drops_old_api_frames():
    host = _Host()
    ticket = LaneTicket(DOMAIN_SCREENSHOT, 1)
    assert host._enqueue_api_text(DOMAIN_SCREENSHOT, ticket, 0, "旧画面\n", "翻译完成") is True
    host._advance_content_epoch(live_render=True)
    assert host._display_queue.is_empty, "新内容推进世代后旧帧被丢弃"
    assert host._enqueue_api_text(DOMAIN_SCREENSHOT, ticket, 0, "迟到旧画面\n", "翻译完成") is False


def test_stream_buffers_until_granted_then_feeds_chunks():
    host = _Host()
    ticket = LaneTicket(DOMAIN_TRANSLATE, 1)
    host._feed_api_stream(DOMAIN_TRANSLATE, ticket, 0, "第一段")
    assert host._display_queue.queued_ticket(DOMAIN_TRANSLATE) == 1
    assert host._body_window.text == ""

    host._pump_display_queue()
    assert host._body_window.text == "第一段"
    assert host._display_queue.owner == (DOMAIN_TRANSLATE, 1)

    host._feed_api_stream(DOMAIN_TRANSLATE, ticket, 0, "第二段")
    assert host._body_window.text == "第一段第二段"

    host._finish_api_stream(DOMAIN_TRANSLATE, ticket, "第一段第二段", "翻译完成")
    assert host._display_queue.owner is None
    assert host.titles[-1] == "翻译完成"


def test_live_content_preempts_stream_and_clears_queue():
    host = _Host()
    ticket = LaneTicket(DOMAIN_TRANSLATE, 1)
    host._feed_api_stream(DOMAIN_TRANSLATE, ticket, 0, "译文")
    host._pump_display_queue()
    assert host._display_queue.owner == (DOMAIN_TRANSLATE, 1)

    host._display_live_text("新台词\n")
    assert host._display_queue.owner is None
    assert host._display_queue.is_empty
    assert host._body_window.text == "新台词\n"
    assert host._content_epoch == 1
