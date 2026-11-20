"""遥控截图批量链路的离线验证（宿主替身，不构造真实 QWidget/不调真实 API）。

覆盖：单装填零变化委托（len==1 → 既有单窗口入口）、抓屏时序锁与批次域
单飞、一次隐藏周期内全区域抓屏与统一恢复、后台线程按创建序串行翻译
（阶段一；阶段三改为并发）、区域级错误/空文本占位不中断、汇总上屏段
结构、逐区域落库容错（单条失败继续）。视觉链路函数经 monkeypatch 替身，
无网络。
"""

from __future__ import annotations

import queue
import threading
from types import SimpleNamespace

from renpy_overlay.screenshot.batch_aggregator import BatchAggregator
from renpy_overlay.stream import screenshot_flow as flow_module
from renpy_overlay.stream.api_lanes import DOMAIN_SCREENSHOT_BATCH, ApiLaneRegistry, LaneTicket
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
        self._lanes = ApiLaneRegistry()
        self._lane_stops: dict = {}
        self._batch_aggregator = BatchAggregator()
        self._content_epoch = 0
        self._capture_in_progress = False
        self._config = SimpleNamespace(
            screenshot_compress_percent=10,
            screenshot_api_concurrency=1,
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

    # ---- 域通道替身（真实实现见 host_core） --------------------------------

    def _start_lane(self, domain):
        ticket = self._lanes.acquire(domain)
        if ticket is None:
            return None
        stop = threading.Event()
        self._lane_stops[ticket] = stop
        return ticket, stop

    def _finish_lane(self, ticket) -> None:
        self._lane_stops.pop(ticket, None)
        self._lanes.release(ticket)

    # ---- 显示/提示替身 -------------------------------------------------------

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

    def _start_batch_worker(self, ticket, epoch, seq, images, colors, stop) -> None:
        self.batch_workers.append(
            {
                "ticket": ticket,
                "epoch": epoch,
                "seq": seq,
                "images": images,
                "colors": colors,
                "stop": stop,
            }
        )


def _current_ticket(host) -> LaneTicket:
    return LaneTicket(DOMAIN_SCREENSHOT_BATCH, host._lanes.latest(DOMAIN_SCREENSHOT_BATCH))


# ---- 单装填委托与抓屏锁 ----------------------------------------------------------


def test_batch_single_target_delegates_to_existing_entry():
    """len==1 零变化委托：直接走既有单窗口入口（不进入批量编排）。"""
    host = _BatchHost()
    window = object()
    host.request_screenshot_translation_batch([window])
    assert host.delegated_single == [window]
    assert host.batch_workers == []
    assert host._lanes.busy(DOMAIN_SCREENSHOT_BATCH) is False


def test_batch_single_empty_list_noop():
    host = _BatchHost()
    host.request_screenshot_translation_batch([])
    assert host.delegated_single == []
    assert host.batch_workers == []


def test_batch_capture_lock_rejected_without_state_change():
    """抓屏时序进行中 → 忽略批量，不占用批次域。"""
    host = _BatchHost()
    host._capture_in_progress = True
    host.request_screenshot_translation_batch([object(), object()])
    assert host._lanes.busy(DOMAIN_SCREENSHOT_BATCH) is False
    assert host.batch_workers == []


def test_batch_not_blocked_by_text_translation_domain(monkeypatch):
    """文本翻译域在途不阻塞批量截图（feat/api-concurrency 核心诉求）。"""
    host = _BatchHost()
    assert host._lanes.acquire("translate") is not None
    monkeypatch.setattr(flow_module.QTimer, "singleShot", lambda _ms, cb: cb())
    host.request_screenshot_translation_batch([object(), object()])
    assert len(host.batch_workers) == 1, "不同域互不阻塞"


def test_batch_closed_host_rejected():
    host = _BatchHost()
    host._closed = True
    host.request_screenshot_translation_batch([object(), object()])
    assert host.batch_workers == []


# ---- 批量编排（一次隐藏周期 + 统一恢复） ------------------------------------------


def test_batch_orchestration_captures_all_regions_in_one_hide_cycle(monkeypatch):
    """多装填：批次域占用、单次 hide 周期抓全部区域、恢复后起 worker。"""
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
    # 提交即占用批次域与抓屏锁、隐藏时序（menu + remote + 流式窗）
    assert host._lanes.busy(DOMAIN_SCREENSHOT_BATCH) is True
    assert host._capture_in_progress is True
    assert host.hides == ["menu", "remote"]
    assert host._set_visible_calls == [False]
    # 定时器回调（主线程终点）：全区域抓屏 + 统一恢复 + worker 启动
    captured["callback"]()
    assert host.shows == ["menu", "remote"]
    assert host._set_visible_calls == [False, True]
    assert host._capture_in_progress is False
    assert len(host.batch_workers) == 1
    worker = host.batch_workers[0]
    assert worker["ticket"].domain == DOMAIN_SCREENSHOT_BATCH
    assert worker["epoch"] == 0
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


# ---- 后台串行 worker（阶段一） ----------------------------------------------------


def test_batch_worker_serial_order_and_queue_message(monkeypatch):
    """串行翻译按创建序推进；完成投递 screenshot_batch_done（含 ticket/epoch）。"""
    host = _BatchHost()
    stop = threading.Event()
    ticket = LaneTicket(DOMAIN_SCREENSHOT_BATCH, 7)

    def fake_region(image, _stop, _options):
        host.translated.append(image)  # 记录实际进入翻译的区域顺序
        return {"text": f"译文-{image}", "error": None, "original_jpeg": b"j", "thumb_jpeg": b"t"}

    host._translate_batch_region = fake_region  # 实例级替身（影子方法）
    host._screenshot_batch_worker(ticket, 3, 7, ["A", "B"], ["RED", "BLUE"], stop, {})
    assert host.translated == ["A", "B"]  # 创建序串行
    assert len(host._queue.items) == 1
    kind, payload = host._queue.items[0]
    assert kind == "screenshot_batch_done"
    assert payload["ticket"] == ticket
    assert payload["epoch"] == 3
    assert payload["seq"] == 7
    assert payload["colors"] == ["RED", "BLUE"]
    assert [r["text"] for r in payload["results"]] == ["译文-A", "译文-B"]
    assert all(r["error"] is None for r in payload["results"])


def test_batch_worker_abort_discards_whole_batch(monkeypatch):
    """任一区域中止（stop 置位）：放弃剩余并丢弃整批（不投递）。"""
    host = _BatchHost()
    stop = threading.Event()
    ticket = LaneTicket(DOMAIN_SCREENSHOT_BATCH, 7)
    monkeypatch.setattr(flow_module, "constrain_aspect_ratio", lambda image: image)
    monkeypatch.setattr(flow_module, "scale_to_percent", lambda image, _p: image)
    monkeypatch.setattr(flow_module, "encode_jpeg_base64", lambda image: b"jpeg")

    def fake_translate(jpeg, abort_check=None, **options):
        stop.set()  # 首个区域翻译期间中止
        return "不该上屏"

    monkeypatch.setattr(flow_module, "translate_image_verified", fake_translate)
    host._screenshot_batch_worker(ticket, 0, 7, ["A", "B"], ["RED", "BLUE"], stop, {})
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


def _handle(host, results, colors, seq=None, ticket=None, epoch=0):
    if ticket is None:
        ticket = _current_ticket(host)
    if seq is None:
        seq = ticket.seq
    ScreenshotFlowMixin._handle_screenshot_batch_done(
        host,
        {
            "ticket": ticket,
            "epoch": epoch,
            "seq": seq,
            "results": results,
            "colors": colors,
        },
    )


def test_batch_done_aggregates_with_block_segments_and_partial_failure():
    """汇总上屏：行首色块 + 文本/错误占位，按创建序逐区域占行；部分失败标题。"""
    host = _BatchHost()
    ticket, _stop = host._start_lane(DOMAIN_SCREENSHOT_BATCH)
    store = _StubStore()
    host._screenshot_store = store
    results = [
        {"text": "译文甲", "error": None, "original_jpeg": b"j1", "thumb_jpeg": b"t1"},
        {"text": None, "error": "balance low", "original_jpeg": None, "thumb_jpeg": None},
        {"text": "   ", "error": None, "original_jpeg": None, "thumb_jpeg": None},
    ]
    _handle(host, results, ["RED", "BLUE", "GREEN"], ticket=ticket)
    assert host.displayed == [
        [
            ("RED", "译文甲"),
            ("BLUE", f"{BATCH_ERROR_PREFIX}balance low"),
            ("GREEN", BATCH_EMPTY_TEXT_PLACEHOLDER),
        ]
    ]
    assert host.titles == ["翻译失败"]  # 含失败区域
    assert host._lanes.busy(DOMAIN_SCREENSHOT_BATCH) is False
    # 仅成功区域落库（失败/空文本不入库）
    assert len(store.inserts) == 1
    assert store.inserts[0]["ocr_text"] == "译文甲"


def test_batch_done_all_success_title_and_ordered_store():
    host = _BatchHost(store=_StubStore())
    ticket, _stop = host._start_lane(DOMAIN_SCREENSHOT_BATCH)
    results = [
        {"text": "甲", "error": None, "original_jpeg": b"j1", "thumb_jpeg": b"t1"},
        {"text": "乙", "error": None, "original_jpeg": b"j2", "thumb_jpeg": b"t2"},
    ]
    _handle(host, results, ["RED", "BLUE"], ticket=ticket)
    assert host.titles == ["翻译完成"]
    assert [r["ocr_text"] for r in host._screenshot_store.inserts] == ["甲", "乙"]  # 创建序


def test_batch_done_stale_ticket_discards_whole_batch():
    """ticket 过期（批量期间有更新请求接管）：整批丢弃，不释放他人域槽。"""
    host = _BatchHost(store=_StubStore())
    stale = LaneTicket(DOMAIN_SCREENSHOT_BATCH, 2)  # 比 latest 更新 → 不可能是当前
    _handle(host, [{"text": "旧", "error": None}], ["RED"], ticket=stale, seq=2)
    assert host.displayed == []
    assert host.titles == []
    assert host._lanes.busy(DOMAIN_SCREENSHOT_BATCH) is False
    assert host._screenshot_store.inserts == []


def test_batch_done_stale_epoch_discards_display_and_store():
    """内容世代过期（新 say/choice 已抢占）：不上屏、不落库。"""
    host = _BatchHost(store=_StubStore())
    ticket, _stop = host._start_lane(DOMAIN_SCREENSHOT_BATCH)
    host._content_epoch = 3
    results = [{"text": "旧画面", "error": None, "original_jpeg": b"j", "thumb_jpeg": b"t"}]
    _handle(host, results, ["RED"], ticket=ticket, epoch=2)
    assert host.displayed == []
    assert host._screenshot_store.inserts == []


def test_batch_done_store_insert_failure_continues_next_region():
    """单条入库异常：记日志继续下一区域（不中断逐区域落库）。"""
    store = _StubStore(explode=True)
    host = _BatchHost(store=store)
    ticket, _stop = host._start_lane(DOMAIN_SCREENSHOT_BATCH)
    results = [
        {"text": "甲", "error": None, "original_jpeg": b"j1", "thumb_jpeg": b"t1"},
        {"text": "乙", "error": None, "original_jpeg": b"j2", "thumb_jpeg": b"t2"},
    ]
    _handle(host, results, ["RED", "BLUE"], ticket=ticket)
    assert len(store.inserts) == 2  # 两条都尝试（异常被吞掉继续）


def test_batch_done_store_none_or_degraded_display_only():
    """store 不可用 / 降级 None：仅显示不入库，不影响上屏与域槽释放。"""
    host = _BatchHost(store=None)
    ticket, _stop = host._start_lane(DOMAIN_SCREENSHOT_BATCH)
    results = [{"text": "甲", "error": None, "original_jpeg": b"j", "thumb_jpeg": b"t"}]
    _handle(host, results, ["RED"], ticket=ticket)
    assert host.displayed and host._lanes.busy(DOMAIN_SCREENSHOT_BATCH) is False

    host2 = _BatchHost(store=_StubStore(return_none=True))
    ticket2, _stop2 = host2._start_lane(DOMAIN_SCREENSHOT_BATCH)
    _handle(host2, results, ["RED"], ticket=ticket2)
    assert host2.displayed and host2._lanes.busy(DOMAIN_SCREENSHOT_BATCH) is False


# ---- 并发区域 worker 与本地汇总（feat/api-concurrency 阶段三） -------------------


def test_region_worker_processes_work_queue(monkeypatch):
    """单 worker 从工作队列取全部区域，逐个投递 screenshot_batch_region。"""
    host = _BatchHost()
    work: queue.Queue = queue.Queue()
    work.put((0, "A"))
    work.put((1, "B"))
    ticket = LaneTicket(DOMAIN_SCREENSHOT_BATCH, 1)

    def fake_region(image, stop, options):
        return {"text": f"译文-{image}", "error": None, "original_jpeg": b"j", "thumb_jpeg": b"t"}

    monkeypatch.setattr(host, "_translate_batch_region", fake_region)
    host._screenshot_batch_region_worker(ticket, 0, 1, work, threading.Event(), {})
    payloads = [item[1] for item in host._queue.items if item[0] == "screenshot_batch_region"]
    assert {payload["index"] for payload in payloads} == {0, 1}


def test_region_workers_run_concurrently(monkeypatch):
    """两个 worker 必须同时在途（Barrier 超时即证明仍是串行）。"""
    host = _BatchHost()
    work: queue.Queue = queue.Queue()
    work.put((0, "A"))
    work.put((1, "B"))
    ticket = LaneTicket(DOMAIN_SCREENSHOT_BATCH, 1)
    barrier = threading.Barrier(2, timeout=2)

    def fake_region(image, stop, options):
        barrier.wait()
        return {"text": image, "error": None, "original_jpeg": None, "thumb_jpeg": None}

    monkeypatch.setattr(host, "_translate_batch_region", fake_region)
    workers = [
        threading.Thread(
            target=host._screenshot_batch_region_worker,
            args=(ticket, 0, 1, work, threading.Event(), {}),
        )
        for _ in range(2)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=3)
    payloads = [item[1] for item in host._queue.items if item[0] == "screenshot_batch_region"]
    assert {payload["index"] for payload in payloads} == {0, 1}


def test_start_batch_worker_spawns_configured_workers(monkeypatch):
    """并发上限 3：起 3 个区域 worker，并启动汇总器跟踪 ticket。"""
    host = _BatchHost()
    host._config.screenshot_api_concurrency = 3
    ticket, stop = host._start_lane(DOMAIN_SCREENSHOT_BATCH)
    spawned: list[tuple] = []

    class _FakeThread:
        def __init__(self, target=None, args=(), name=None, daemon=None):
            spawned.append((target, args, name))

        def start(self):
            pass

    monkeypatch.setattr(flow_module.threading, "Thread", _FakeThread)
    monkeypatch.setattr(flow_module.QTimer, "singleShot", lambda _ms, cb: None)
    ScreenshotFlowMixin._start_batch_worker(
        host, ticket, 0, ticket.seq, ["A", "B", "C"], ["RED", "BLUE", "GREEN"], stop
    )
    region_workers = [item for item in spawned if item[0] == host._screenshot_batch_region_worker]
    assert len(region_workers) == 3
    assert host._batch_aggregator.current_ticket == ticket


def test_batch_region_aggregation_out_of_order_displays_once():
    """乱序回执：本地汇总后按区域创建序带色块一次上屏，并按序落库。"""
    host = _BatchHost(store=_StubStore())
    ticket, _stop = host._start_lane(DOMAIN_SCREENSHOT_BATCH)
    host._batch_aggregator.start(ticket, 2, ["RED", "BLUE"])
    host._handle_screenshot_batch_region(
        {
            "ticket": ticket,
            "epoch": 0,
            "seq": ticket.seq,
            "index": 1,
            "result": {"text": "乙", "error": None, "original_jpeg": b"j2", "thumb_jpeg": b"t2"},
        }
    )
    assert host.displayed == [], "未到齐不上屏"
    host._handle_screenshot_batch_region(
        {
            "ticket": ticket,
            "epoch": 0,
            "seq": ticket.seq,
            "index": 0,
            "result": {"text": "甲", "error": None, "original_jpeg": b"j1", "thumb_jpeg": b"t1"},
        }
    )
    assert host.displayed == [[("RED", "甲"), ("BLUE", "乙")]]
    assert host.titles == ["翻译完成"]
    assert host._lanes.busy(DOMAIN_SCREENSHOT_BATCH) is False
    assert [record["ocr_text"] for record in host._screenshot_store.inserts] == ["甲", "乙"]


def test_batch_timeout_fills_missing_with_placeholder():
    """看门狗超时：缺失区域按错误占位收尾，整批仍一次上屏。"""
    host = _BatchHost(store=_StubStore())
    ticket, _stop = host._start_lane(DOMAIN_SCREENSHOT_BATCH)
    host._batch_aggregator.start(ticket, 2, ["RED", "BLUE"])
    host._handle_screenshot_batch_region(
        {
            "ticket": ticket,
            "epoch": 0,
            "seq": ticket.seq,
            "index": 0,
            "result": {"text": "甲", "error": None, "original_jpeg": b"j", "thumb_jpeg": b"t"},
        }
    )
    host._finalize_batch_timeout(ticket, 0, ticket.seq)
    assert host.displayed == [[("RED", "甲"), ("BLUE", f"{BATCH_ERROR_PREFIX}请求超时")]]
    assert host.titles == ["翻译失败"]
    assert host._lanes.busy(DOMAIN_SCREENSHOT_BATCH) is False
