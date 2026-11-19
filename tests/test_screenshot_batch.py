"""遥控截图批量链路的离线验证（宿主替身，不构造真实 QWidget/不调真实 API）。

覆盖：单装填零变化委托（len==1 → 既有单窗口入口）、批量互斥与 seq 语义、
一次隐藏周期内全区域抓屏与统一恢复、后台线程按创建序串行翻译（严格单
请求；任一中止丢弃整批）、区域级错误/空文本占位不中断、汇总上屏段结构、
逐区域落库容错（单条失败继续）。视觉链路函数经 monkeypatch 替身，无网络。
"""

from __future__ import annotations

import threading
from types import SimpleNamespace

from renpy_overlay.stream import screenshot_flow as flow_module
from renpy_overlay.stream.screenshot_flow import (
    BATCH_EMPTY_TEXT_PLACEHOLDER,
    BATCH_ERROR_PREFIX,
    ScreenshotFlowMixin,
)

RED = SimpleNamespace(name=lambda: "#ff3232")  # 边框色替身（仅透传，不做颜色运算）


class _StubStore:
    """ScreenshotStore 替身：记录写入；explode=抛异常，return_none=降级 None。"""

    def __init__(self, explode: bool = False, return_none: bool = False) -> None:
        self.explode = explode
        self.return_none = return_none
        self.inserts: list[dict] = []

    def insert(self, **kwargs) -> int | None:
        self.inserts.append(kwargs)
        if self.explode:
            raise RuntimeError("db boom")
        return None if self.return_none else len(self.inserts)


class _StubQueue:
    """queue.Queue 替身：记录入队消息。"""

    def __init__(self) -> None:
        self.items: list[tuple] = []

    def put(self, item) -> None:
        self.items.append(item)


class _BatchHost(ScreenshotFlowMixin):
    """批量链路宿主替身：记录编排副作用；_start_batch_worker 不起真线程。"""

    def __init__(self, store=None) -> None:
        self._closed = False
        self._translating = False
        self._recognizing = False
        self._chat_busy = False
        self._translation_seq = 1
        self._config = SimpleNamespace(
            screenshot_compress_percent=10,
            api_base_url_vision="",
            api_base_url="http://main",
            api_timeout=30.0,
            model_vision="vmodel",
            api_key_vision="",
            enable_thinking=False,
            reasoning_effort="none",
            screenshot_prompt="p",
            screenshot_retry_prompt="rp",
            screenshot_verify_translation=False,
        )
        self._queue = _StubQueue()
        self._screenshot_store = store
        self._quick_menu = SimpleNamespace(
            hide_all=lambda: self.hides.append("menu"), show_all=lambda: self.shows.append("menu")
        )
        self._remote_screenshot = SimpleNamespace(
            hide_windows=lambda: self.hides.append("remote"),
            show_windows=lambda: self.shows.append("remote"),
        )
        self._visible = True
        self._set_visible_calls: list[bool] = []
        self._body_hwnd = 11
        self._title_hwnd = 22
        self.displayed: list[list] = []
        self.titles: list[str] = []
        self.hides: list[str] = []
        self.shows: list[str] = []
        self.batch_workers: list[dict] = []
        self.delegated_single: list[object] = []
        self.translated: list[object] = []

    def _set_visible(self, visible: bool) -> None:
        self._visible = visible
        self._set_visible_calls.append(visible)

    def _update_title(self, text: str) -> None:
        self.titles.append(text)

    def _display_segmented(self, segments) -> None:
        self.displayed.append(segments)

    def _display_text(self, text: str) -> None:
        self.displayed.append(text)

    def request_screenshot_translation(self, window) -> None:
        self.delegated_single.append(window)

    def _start_batch_worker(self, seq, images, colors, stop) -> None:
        self.batch_workers.append({"seq": seq, "images": images, "colors": colors, "stop": stop})


# ---- 单装填委托与互斥 ------------------------------------------------------------


def test_batch_single_target_delegates_to_existing_entry():
    """len==1 零变化委托：直接走既有单窗口入口（不进入批量编排）。"""
    host = _BatchHost()
    window = object()
    host.request_screenshot_translation_batch([window])
    assert host.delegated_single == [window]
    assert host.batch_workers == []
    assert not host._translating


def test_batch_single_empty_list_noop():
    host = _BatchHost()
    host.request_screenshot_translation_batch([])
    assert host.delegated_single == []
    assert host.batch_workers == []


def test_batch_busy_rejected_without_state_change():
    """在途互斥（翻译/识曲/对话任一忙碌）→ 忽略批量，不改互斥与 seq。"""
    host = _BatchHost()
    host._translating = True
    host.request_screenshot_translation_batch([object(), object()])
    assert host._translating is True
    assert host._translation_seq == 1
    assert host.batch_workers == []


def test_batch_closed_host_rejected():
    host = _BatchHost()
    host._closed = True
    host.request_screenshot_translation_batch([object(), object()])
    assert host.batch_workers == []


# ---- 批量编排（一次隐藏周期 + 统一恢复） ------------------------------------------


def test_batch_orchestration_captures_all_regions_in_one_hide_cycle(monkeypatch):
    """多装填：互斥全程占用、seq 仅自增一次、单次 hide 周期抓全部区域。"""
    import threading

    host = _BatchHost()
    wins = [
        SimpleNamespace(hwnd=1, border_color="RED"),
        SimpleNamespace(hwnd=2, border_color="BLUE"),
    ]
    bboxes = [(0, 0, 10, 10), (5, 5, 10, 10)]
    monkeypatch.setattr(flow_module.win32api, "window_rect", lambda hwnd: bboxes[hwnd - 1])
    monkeypatch.setattr(flow_module.win32api, "window_xywh", lambda hwnd: (0, 0, 8, 8))
    monkeypatch.setattr(flow_module.win32api, "move_window", lambda *a, **k: None)
    captured = {}
    monkeypatch.setattr(
        flow_module.QTimer,
        "singleShot",
        lambda _ms, cb: captured.update(callback=cb),
    )
    images = ["IMG1", "IMG2"]
    monkeypatch.setattr(flow_module, "capture_region", lambda bbox: images[bboxes.index(bbox)])

    host.request_screenshot_translation_batch(wins)
    # 提交即占用互斥、seq 一次自增、隐藏时序（menu + remote + 流式窗）
    assert host._translating is True
    assert host._translation_seq == 2
    assert host.hides == ["menu", "remote"]
    assert host._set_visible_calls == [False]
    # 定时器回调（主线程终点）：全区域抓屏 + 统一恢复 + 串行线程启动
    captured["callback"]()
    assert host.shows == ["menu", "remote"]
    assert host._set_visible_calls == [False, True]
    assert len(host.batch_workers) == 1
    worker = host.batch_workers[0]
    assert worker["seq"] == 2
    assert worker["images"] == ["IMG1", "IMG2"]  # 创建序
    assert worker["colors"] == ["RED", "BLUE"]  # 边框色快照
    assert isinstance(worker["stop"], threading.Event)


def test_batch_orchestration_bbox_failure_becomes_placeholder_slot(monkeypatch):
    """单目标 bbox 定位失败：该槽按错误占位处理，不影响其余区域抓屏。"""
    host = _BatchHost()
    wins = [
        SimpleNamespace(hwnd=1, border_color="RED"),
        SimpleNamespace(hwnd=2, border_color="BLUE"),
    ]

    def fake_rect(hwnd):
        if hwnd == 1:
            raise RuntimeError("gone")
        return (5, 5, 10, 10)

    monkeypatch.setattr(flow_module.win32api, "window_rect", fake_rect)
    monkeypatch.setattr(flow_module.win32api, "window_xywh", lambda hwnd: (0, 0, 8, 8))
    monkeypatch.setattr(flow_module.win32api, "move_window", lambda *a, **k: None)
    monkeypatch.setattr(flow_module.QTimer, "singleShot", lambda _ms, cb: cb())
    monkeypatch.setattr(flow_module, "capture_region", lambda bbox: "IMG2")

    host.request_screenshot_translation_batch(wins)
    worker = host.batch_workers[0]
    assert worker["images"] == [None, "IMG2"]  # 槽位保留（错误占位），其余照常


# ---- 后台串行 worker --------------------------------------------------------------


def test_batch_worker_serial_order_and_queue_message(monkeypatch):
    """串行翻译按创建序推进（严格单请求）；完成投递 screenshot_batch_done。"""
    host = _BatchHost()
    stop = threading.Event()

    def fake_region(image, _stop, _options):
        host.translated.append(image)  # 记录实际进入翻译的区域顺序
        return {"text": f"译文-{image}", "error": None, "original_jpeg": b"j", "thumb_jpeg": b"t"}

    host._translate_batch_region = fake_region  # 实例级替身（影子方法）
    host._screenshot_batch_worker(7, ["A", "B"], ["RED", "BLUE"], stop, {})
    assert host.translated == ["A", "B"]  # 创建序串行
    assert len(host._queue.items) == 1
    kind, payload = host._queue.items[0]
    assert kind == "screenshot_batch_done"
    assert payload["seq"] == 7
    assert payload["colors"] == ["RED", "BLUE"]
    assert [r["text"] for r in payload["results"]] == ["译文-A", "译文-B"]
    assert all(r["error"] is None for r in payload["results"])


def test_batch_worker_abort_discards_whole_batch(monkeypatch):
    """任一区域中止（stop 置位）：放弃剩余并丢弃整批（不投递）。"""
    host = _BatchHost()
    stop = threading.Event()
    monkeypatch.setattr(flow_module, "constrain_aspect_ratio", lambda image: image)
    monkeypatch.setattr(flow_module, "scale_to_percent", lambda image, _p: image)
    monkeypatch.setattr(flow_module, "encode_jpeg_base64", lambda image: b"jpeg")

    def fake_translate(jpeg, abort_check=None, **options):
        stop.set()  # 首个区域翻译期间中止
        return "不该上屏"

    monkeypatch.setattr(flow_module, "translate_image_verified", fake_translate)
    host._screenshot_batch_worker(7, ["A", "B"], ["RED", "BLUE"], stop, {})
    assert host._queue.items == []


def test_translate_batch_region_error_slot_without_interrupt(monkeypatch):
    """区域 API 异常：该槽收敛为错误占位（不抛出、不中断批量）。"""
    host = _BatchHost()
    stop = threading.Event()
    monkeypatch.setattr(flow_module, "constrain_aspect_ratio", lambda image: image)
    monkeypatch.setattr(flow_module, "scale_to_percent", lambda image, _p: image)
    monkeypatch.setattr(flow_module, "encode_jpeg_base64", lambda image: b"jpeg")

    def fake_translate(jpeg, abort_check=None, **options):
        raise RuntimeError("balance low")

    monkeypatch.setattr(flow_module, "translate_image_verified", fake_translate)
    result = host._translate_batch_region("IMG", stop, {})
    assert result["text"] is None
    assert result["error"] == "balance low"
    assert result["original_jpeg"] is None


def test_translate_batch_region_none_image_error_slot():
    """抓屏失败的槽（image=None）→ 「无法获取区域画面」错误占位。"""
    host = _BatchHost()
    result = host._translate_batch_region(None, threading.Event(), {})
    assert result == {
        "text": None,
        "error": "无法获取区域画面",
        "original_jpeg": None,
        "thumb_jpeg": None,
    }


# ---- 批量收尾：汇总上屏与逐区域落库 -------------------------------------------------


def _handle(host, results, colors, seq=2):
    ScreenshotFlowMixin._handle_screenshot_batch_done(
        host, {"seq": seq, "results": results, "colors": colors}
    )


def test_batch_done_aggregates_with_block_segments_and_partial_failure():
    """汇总上屏：行首色块 + 文本/错误占位，按创建序逐区域占行；部分失败标题。"""
    host = _BatchHost()
    host._translation_seq = 2
    host._translating = True
    store = _StubStore()
    host._screenshot_store = store
    results = [
        {"text": "译文甲", "error": None, "original_jpeg": b"j1", "thumb_jpeg": b"t1"},
        {"text": None, "error": "balance low", "original_jpeg": None, "thumb_jpeg": None},
        {"text": "   ", "error": None, "original_jpeg": None, "thumb_jpeg": None},
    ]
    _handle(host, results, ["RED", "BLUE", "GREEN"])
    assert host.displayed == [
        [
            ("RED", "译文甲"),
            ("BLUE", f"{BATCH_ERROR_PREFIX}balance low"),
            ("GREEN", BATCH_EMPTY_TEXT_PLACEHOLDER),
        ]
    ]
    assert host.titles == ["翻译失败"]  # 含失败区域
    assert host._translating is False
    # 仅成功区域落库（失败/空文本不入库）
    assert len(store.inserts) == 1
    assert store.inserts[0]["ocr_text"] == "译文甲"


def test_batch_done_all_success_title_and_ordered_store():
    host = _BatchHost(store=_StubStore())
    host._translation_seq = 2
    host._translating = True
    results = [
        {"text": "甲", "error": None, "original_jpeg": b"j1", "thumb_jpeg": b"t1"},
        {"text": "乙", "error": None, "original_jpeg": b"j2", "thumb_jpeg": b"t2"},
    ]
    _handle(host, results, ["RED", "BLUE"])
    assert host.titles == ["翻译完成"]
    assert [r["ocr_text"] for r in host._screenshot_store.inserts] == ["甲", "乙"]  # 创建序


def test_batch_done_stale_seq_discards_whole_batch():
    """seq 过期（批量期间有更新请求接管）：整批丢弃，不释放他人互斥。"""
    host = _BatchHost(store=_StubStore())
    host._translation_seq = 5
    host._translating = False  # 已被新请求接管置位，此处保持
    _handle(host, [{"text": "旧", "error": None}], ["RED"], seq=2)
    assert host.displayed == []
    assert host.titles == []
    assert host._translating is False  # 未误释放新请求的互斥
    assert host._screenshot_store.inserts == []


def test_batch_done_store_insert_failure_continues_next_region():
    """单条入库异常：记日志继续下一区域（不中断逐区域落库）。"""
    store = _StubStore(explode=True)
    host = _BatchHost(store=store)
    host._translation_seq = 2
    results = [
        {"text": "甲", "error": None, "original_jpeg": b"j1", "thumb_jpeg": b"t1"},
        {"text": "乙", "error": None, "original_jpeg": b"j2", "thumb_jpeg": b"t2"},
    ]
    _handle(host, results, ["RED", "BLUE"])
    assert len(store.inserts) == 2  # 两条都尝试（异常被吞掉继续）


def test_batch_done_store_none_or_degraded_display_only():
    """store 不可用 / 降级 None：仅显示不入库，不影响上屏与互斥释放。"""
    host = _BatchHost(store=None)
    host._translation_seq = 2
    host._translating = True
    results = [{"text": "甲", "error": None, "original_jpeg": b"j", "thumb_jpeg": b"t"}]
    _handle(host, results, ["RED"])
    assert host.displayed and host._translating is False

    host2 = _BatchHost(store=_StubStore(return_none=True))
    host2._translation_seq = 2
    host2._translating = True
    _handle(host2, results, ["RED"])
    assert host2.displayed and host2._translating is False
