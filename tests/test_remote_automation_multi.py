"""遥控器自动化多瞄准器批量轮的离线验证（stub 注入，不构造 QWidget/不调 API）。

覆盖：roster 建立（区域创建序）、首轮逐区域缓存优先、严格单在途串行
提交与回执续投、各瞄准器独立判变、忙碌保持逐瞄准器化、重启轮跳缓存、
settle 聚合提示、wave 首清屏/追加/收拢重开、装填变化与目标销毁停止
周期、单装填（len==1）委托既有单值机制。单值机制全量用例见
tests/test_remote_automation.py。
"""

from __future__ import annotations

from PIL import Image

from renpy_overlay.screenshot.remote_automation import (
    RemoteAutomationController,
    exact_signature,
)


def _img(value: int) -> Image.Image:
    """确定性恒色图（不同 value = 不同签名，作判变素材）。"""
    return Image.new("RGB", (64, 48), (value, value, value))


class _StubTimer:
    """周期计时器替身：记录 running 与 on_tick。"""

    def __init__(self) -> None:
        self.on_tick = None
        self.running = False

    def start(self) -> None:
        self.running = True

    def stop(self) -> None:
        self.running = False


class _StubWindow:
    """装填目标（截图区域窗口）替身：边框色即 wave 色块颜色。"""

    def __init__(self, name: str, color: str) -> None:
        self.name = name
        self.border_color = color


class _MultiHarness:
    """控制器 + 多瞄准器注入记录器（截图按窗口名分发图/bbox）。"""

    def __init__(
        self, settle_frames: int = 1, submit_ok: bool = True, max_inflight: int = 1
    ) -> None:
        self.timer = _StubTimer()
        self.images: dict[str, Image.Image] = {}
        self.fail_bbox: set[str] = set()
        self.busy = False
        self.submit_ok = submit_ok
        self.submitted: list[tuple[_StubWindow, object]] = []
        self.display_batches: list[tuple[list, bool]] = []
        self.notified: list[str] = []
        self.settle_events: list[bool] = []
        self.arm_hides = 0
        self.controller = RemoteAutomationController(
            interval=0.5,
            cache_size=8,
            has_windows=lambda: True,
            is_busy=lambda: self.busy,
            display=lambda text: None,
            submit=self._submit,
            notify=self.notified.append,
            suppress_frame=lambda window, suppressed: None,
            get_windows_hidden=lambda: False,
            set_windows_hidden=lambda value: None,
            hide_arm_before_capture=self._hide_arm,
            bbox_provider=self._bbox,
            capture_fn=self._capture,
            timer_factory=self._make_timer,
            settle_frames=settle_frames,
            settle_callback=self.settle_events.append,
            display_batch=self._display_batch,
            max_inflight=max_inflight,
        )

    def _hide_arm(self) -> None:
        self.arm_hides += 1

    def _submit(self, window, image, signature) -> bool:
        if not self.submit_ok:
            return False
        self.submitted.append((window, signature))
        return True

    def _bbox(self, window):
        if window.name in self.fail_bbox:
            raise RuntimeError("window gone")
        return window.name  # bbox = 窗口名（capture 按名取图）

    def _capture(self, bbox) -> Image.Image:
        return self.images[bbox]

    def _make_timer(self, interval_ms, on_tick) -> _StubTimer:
        self.timer.on_tick = on_tick
        return self.timer

    def _display_batch(self, segments, first: bool) -> None:
        self.display_batches.append((segments, first))

    def tick(self) -> None:
        self.timer.on_tick()

    def start_multi_round(self, targets) -> None:
        self.controller.set_enabled(True)
        self.controller.on_trigger_clicked(targets)


def _two_targets():
    return _StubWindow("w1", "RED"), _StubWindow("w2", "BLUE")


# ---- 首轮：缓存优先 + 严格单在途 + 回执续投 ----------------------------------------


def test_multi_first_round_serial_submit_and_chained_continuation():
    """首轮：两区域均未命中 → 先提交一个（默认 max_inflight=1）；回执续投。"""
    harness = _MultiHarness()
    w1, w2 = _two_targets()
    a1, b1 = _img(10), _img(200)
    harness.images = {"w1": a1, "w2": b1}
    harness.start_multi_round([w1, w2])
    assert harness.controller.multi_active
    assert harness.arm_hides == 1  # 轮次抓屏前隐藏瞄准器一次
    assert [w for w, _ in harness.submitted] == [w1]  # 默认严格单在途：仅首个
    assert harness.timer.running
    # 回执 1 → 未到齐不显示；立即续投 w2
    harness.controller.on_translation_result(exact_signature(a1), "译文1", region_index=0)
    assert harness.display_batches == [], "整轮汇总：未到齐不上屏"
    assert [w for w, _ in harness.submitted] == [w1, w2]
    # 回执 2 → 整轮一次上屏（区域创建序）并提示翻译完成
    harness.controller.on_translation_result(exact_signature(b1), "译文2", region_index=1)
    assert harness.display_batches == [([("RED", "译文1"), ("BLUE", "译文2")], True)]
    assert harness.notified == ["翻译完成"]


def test_multi_failed_receipt_clears_in_flight_and_continues_chain():
    """失败/中止回执（text=None）：清在途、不污染缓存，回执续投照常。"""
    harness = _MultiHarness()
    w1, w2 = _two_targets()
    harness.images = {"w1": _img(10), "w2": _img(200)}
    harness.start_multi_round([w1, w2])
    aimer1 = harness.controller._aimers[0]
    assert aimer1.in_flight is True
    harness.controller.on_translation_result(exact_signature(_img(10)), None, region_index=0)
    assert aimer1.in_flight is False  # 失败回执同样清在途
    assert aimer1.pending_region is None
    assert [w for w, _ in harness.submitted] == [w1, w2]  # 严格串行续投下一个
    assert harness.display_batches == []  # 失败不上屏
    assert len(harness.controller._cache) == 0  # 失败不污染缓存


def test_multi_first_round_cache_hit_displays_without_api():
    """首轮缓存优先：命中区域累积到整轮汇总，不占在途槽；未命中区域提交。"""
    harness = _MultiHarness()
    w1, w2 = _two_targets()
    a1, b1 = _img(10), _img(200)
    harness.images = {"w1": a1, "w2": b1}
    harness.controller._cache.put(exact_signature(a1), "缓存1")
    harness.start_multi_round([w1, w2])
    assert harness.display_batches == [], "缓存命中先累积，等待整轮汇总"
    assert [w for w, _ in harness.submitted] == [w2]  # 仅未命中区域走 API
    harness.controller.on_translation_result(exact_signature(b1), "译文2", region_index=1)
    assert harness.display_batches == [([("RED", "缓存1"), ("BLUE", "译文2")], True)]


def test_multi_restart_round_skips_caches_for_all_aimers():
    """重启轮（auto 态再次单击 A）：跳过两级缓存强制逐区域串行提交（决议 A5）。"""
    harness = _MultiHarness()
    w1, w2 = _two_targets()
    a1, b1 = _img(10), _img(200)
    harness.images = {"w1": a1, "w2": b1}
    harness.start_multi_round([w1, w2])
    harness.controller.on_translation_result(exact_signature(a1), "译文1", region_index=0)
    harness.controller.on_translation_result(exact_signature(b1), "译文2", region_index=1)
    submitted_before = len(harness.submitted)
    displays_before = len(harness.display_batches)
    # 当前画面签名均已进内存缓存；再次单击 A = 重启轮 → 必须跳缓存强制提交
    harness.controller.on_trigger_clicked([w1, w2])
    assert len(harness.submitted) == submitted_before + 1  # 首个区域已提交
    assert harness.submitted[-1][0] is w1
    assert len(harness.display_batches) == displays_before  # 无缓存命中显示


# ---- 独立判变与忙碌保持 -----------------------------------------------------------


def test_multi_independent_judging_only_changed_region_submits():
    """各瞄准器独立判变：仅变化区域提交，未变化区域不参与。"""
    harness = _MultiHarness()
    w1, w2 = _two_targets()
    a1, b1 = _img(10), _img(200)
    harness.images = {"w1": a1, "w2": b1}
    harness.start_multi_round([w1, w2])
    harness.controller.on_translation_result(exact_signature(a1), "译文1", region_index=0)
    harness.controller.on_translation_result(exact_signature(b1), "译文2", region_index=1)
    submitted_before = len(harness.submitted)
    a2 = _img(60)  # 仅 w1 画面变化
    harness.images["w1"] = a2
    harness.tick()
    assert len(harness.submitted) == submitted_before + 1
    assert harness.submitted[-1][0] is w1
    assert harness.submitted[-1][1] == exact_signature(a2)


def test_multi_busy_holds_change_per_aimer_then_serial_recover():
    """忙碌保持逐瞄准器化：不比较不提交；恢复后按创建序串行补交。"""
    harness = _MultiHarness()
    w1, w2 = _two_targets()
    harness.images = {"w1": _img(10), "w2": _img(200)}
    harness.start_multi_round([w1, w2])
    # 首轮两个都在提交队列：完成首个回执后再驱动 tick
    harness.controller.on_translation_result(exact_signature(_img(10)), "译文1", region_index=0)
    harness.controller.on_translation_result(exact_signature(_img(200)), "译文2", region_index=1)
    submitted_before = len(harness.submitted)
    harness.busy = True
    harness.images["w1"] = _img(61)  # 两区域都变化
    harness.images["w2"] = _img(201)
    harness.tick()
    assert len(harness.submitted) == submitted_before  # 忙碌不提交
    harness.busy = False
    harness.tick()  # 恢复：w1 先提交（严格单在途），w2 就绪等待
    assert [w for w, _ in harness.submitted[submitted_before:]] == [w1]
    harness.controller.on_translation_result(exact_signature(_img(61)), "译文甲", region_index=0)
    assert [w for w, _ in harness.submitted[submitted_before:]] == [w1, w2]  # 回执续投


def test_multi_settle_aggregated_callback_enter_and_exit():
    """settle_frames=3：全部进入观察聚合提示 True；达标提交后聚合 False。"""
    harness = _MultiHarness(settle_frames=3)
    w1, w2 = _two_targets()
    harness.images = {"w1": _img(10), "w2": _img(200)}
    harness.start_multi_round([w1, w2])
    assert harness.settle_events == [True]  # 两瞄准器进入观察（聚合一次）
    assert harness.submitted == []  # 观察期不提交
    harness.tick()  # 帧 2/3
    harness.tick()  # 帧 3/3 → 全部达标就绪 → 首个提交
    assert harness.settle_events == [True, False]
    assert [w for w, _ in harness.submitted] == [w1]


# ---- wave 收拢与重开 ---------------------------------------------------------------


def test_multi_wave_reopens_with_clear_on_new_change_after_close():
    """wave 收拢后新变化：下一结果重新清屏（first=True）开启新汇总窗口。"""
    harness = _MultiHarness()
    w1, w2 = _two_targets()
    harness.images = {"w1": _img(10), "w2": _img(200)}
    harness.start_multi_round([w1, w2])
    harness.controller.on_translation_result(exact_signature(_img(10)), "译文1", region_index=0)
    harness.controller.on_translation_result(exact_signature(_img(200)), "译文2", region_index=1)
    assert harness.notified == ["翻译完成"]  # 第一波收拢
    a2 = _img(90)
    harness.images["w1"] = a2
    harness.tick()  # w1 判变 → 提交
    harness.controller.on_translation_result(exact_signature(a2), "译文3", region_index=0)
    assert harness.display_batches[-1] == ([("RED", "译文3")], True)  # 新波清屏
    assert harness.notified == ["翻译完成", "翻译完成"]  # 第二波收拢再次提示


# ---- 停止与复位 -------------------------------------------------------------------


def test_multi_armed_changed_stops_cycle_and_clears_roster():
    """任一瞄准器装填变化：停止周期并清除 roster（下次 A 单击重建）。"""
    harness = _MultiHarness()
    w1, w2 = _two_targets()
    harness.images = {"w1": _img(10), "w2": _img(200)}
    harness.start_multi_round([w1, w2])
    harness.controller.on_armed_changed(None)
    assert harness.controller.multi_active is False
    assert harness.controller._running is False
    assert harness.timer.running is False


def test_multi_target_dead_stops_whole_cycle():
    """任一装填目标区域不可用（销毁竞态）：整体安全停止回 ready。"""
    harness = _MultiHarness()
    w1, w2 = _two_targets()
    harness.images = {"w1": _img(10), "w2": _img(200)}
    harness.start_multi_round([w1, w2])
    harness.fail_bbox.add("w2")
    harness.tick()
    assert harness.controller._running is False
    assert harness.controller.multi_active is False


def test_multi_tick_hides_aimers_once_per_round():
    """每轮（首轮与每个周期 tick）抓屏前仅隐藏一次瞄准器组（契约回调）。"""
    harness = _MultiHarness()
    w1, w2 = _two_targets()
    harness.images = {"w1": _img(10), "w2": _img(200)}
    harness.start_multi_round([w1, w2])
    assert harness.arm_hides == 1
    harness.tick()
    assert harness.arm_hides == 2


# ---- 单装填兼容与宿主路由辅助 --------------------------------------------------------


def test_single_target_list_delegates_to_single_machine():
    """单装填列表（len==1）：走既有单值机制，multi_active 恒 False。"""
    harness = _MultiHarness()
    w1 = _StubWindow("w1", "RED")
    harness.images = {"w1": _img(10)}
    harness.start_multi_round([w1])
    assert harness.controller.multi_active is False
    assert harness.controller._armed is w1  # 单值机制字段
    assert [w for w, _ in harness.submitted] == [w1]


def test_region_index_for_and_multi_active_helpers():
    """宿主路由辅助：multi_active 与 region_index_for 随 roster 生命周期。"""
    harness = _MultiHarness()
    w1, w2 = _two_targets()
    harness.images = {"w1": _img(10), "w2": _img(200)}
    assert harness.controller.multi_active is False
    assert harness.controller.region_index_for(w1) is None
    harness.start_multi_round([w1, w2])
    assert harness.controller.multi_active is True
    assert harness.controller.region_index_for(w1) == 0
    assert harness.controller.region_index_for(w2) == 1
    assert harness.controller.region_index_for(object()) is None
    harness.controller.on_armed_changed(None)
    assert harness.controller.multi_active is False


# ---- 并发提交与整轮汇总（feat/api-concurrency 阶段三） -------------------------


def test_multi_concurrent_submit_up_to_max_inflight():
    """max_inflight=3：三个区域同时提交；乱序回执后按创建序一次上屏。"""
    harness = _MultiHarness(max_inflight=3)
    w1 = _StubWindow("w1", "RED")
    w2 = _StubWindow("w2", "BLUE")
    w3 = _StubWindow("w3", "GREEN")
    harness.images = {"w1": _img(10), "w2": _img(200), "w3": _img(120)}
    harness.start_multi_round([w1, w2, w3])
    assert [w for w, _ in harness.submitted] == [w1, w2, w3], "并发上限内全部提交"

    # 乱序回执：2 → 0 → 1
    harness.controller.on_translation_result(exact_signature(_img(120)), "译文3", region_index=2)
    harness.controller.on_translation_result(exact_signature(_img(10)), "译文1", region_index=0)
    assert harness.display_batches == []
    harness.controller.on_translation_result(exact_signature(_img(200)), "译文2", region_index=1)
    assert harness.display_batches == [
        (
            [("RED", "译文1"), ("BLUE", "译文2"), ("GREEN", "译文3")],
            True,
        )
    ]
    assert harness.notified == ["翻译完成"]


def test_multi_max_inflight_caps_and_refills_on_receipt():
    """max_inflight=2 + 3 区域：先提交 2 个，回执后立即补投第 3 个。"""
    harness = _MultiHarness(max_inflight=2)
    w1 = _StubWindow("w1", "RED")
    w2 = _StubWindow("w2", "BLUE")
    w3 = _StubWindow("w3", "GREEN")
    harness.images = {"w1": _img(10), "w2": _img(200), "w3": _img(120)}
    harness.start_multi_round([w1, w2, w3])
    assert [w for w, _ in harness.submitted] == [w1, w2]

    harness.controller.on_translation_result(exact_signature(_img(10)), "译文1", region_index=0)
    assert [w for w, _ in harness.submitted] == [w1, w2, w3], "回执后续投第三个"


def test_multi_failure_receipt_uses_placeholder_and_failed_title():
    """失败回执由宿主传 display_text/ok：整轮含占位行，标题为「翻译失败」。"""
    harness = _MultiHarness(max_inflight=2)
    w1, w2 = _two_targets()
    harness.images = {"w1": _img(10), "w2": _img(200)}
    harness.start_multi_round([w1, w2])
    harness.controller.on_translation_result(
        exact_signature(_img(10)),
        "译文1",
        region_index=0,
        display_text="译文1",
        ok=True,
    )
    harness.controller.on_translation_result(
        exact_signature(_img(200)),
        None,
        region_index=1,
        display_text="翻译失败：请求超时",
        ok=False,
    )
    assert harness.display_batches == [([("RED", "译文1"), ("BLUE", "翻译失败：请求超时")], True)]
    assert harness.notified == ["翻译失败"]
