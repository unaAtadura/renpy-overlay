"""遥控截图控制器的离线验证：纯函数 + stub 注入，不构造真实 QWidget。

覆盖：矩形相交判定、多瞄准器装填仲裁（驻留保持、创建序抢占、同区域
互斥、全空/候选失效）、快捷键模式开/关的窗口生成与销毁（配置开关、
幂等、未创建安全）、A 单击分发（已装填 → 宿主 trigger 收到按区域创建
序排序的目标列表；未装填 → 忽略）、同区域互斥与占用拒绝日志、失效
目标回收、截图期间隐藏/恢复与 shutdown 的 no-op 安全、初始摆放，
配置初值 remote_screenshot_hide 的生成不自动显示与用户操作优先。

在途 API 互斥由宿主 request_screenshot_translation_batch 负责（同一时刻
只允许一个在途），控制器不重复实现——故此处无互斥相关用例。
"""

from __future__ import annotations

import pytest
from PyQt6.QtCore import QCoreApplication
from PyQt6.QtGui import QColor

from renpy_overlay.screenshot.remote_screenshot import (
    INITIAL_GAP,
    RemoteScreenshotController,
    plan_arm_assignments,
    rects_intersect,
    resolve_window_visibility,
)

#: 摆放参照点（注入的屏幕中心源返回值）
_CENTER = (800, 450)


@pytest.fixture(scope="module", autouse=True)
def _qt_core_app():
    """控制器不构造真实 QWidget：无显示环境下用 QCoreApplication 兜底。"""
    app = QCoreApplication.instance()
    if app is None:
        app = QCoreApplication([])
    yield app


# ---- stub：窗口与几何 -----------------------------------------------------------


class _FakeGeometry:
    """geometry() 返回值的鸭子 stub（Qt QRect 风格只读访问器）。"""

    def __init__(self, x: int, y: int, w: int, h: int) -> None:
        self._rect = (x, y, w, h)

    def x(self) -> int:
        return self._rect[0]

    def y(self) -> int:
        return self._rect[1]

    def width(self) -> int:
        return self._rect[2]

    def height(self) -> int:
        return self._rect[3]


class _StubWindow:
    """A/B 或截图窗口的 stub：几何 + show/hide/close/deleteLater 记录。"""

    def __init__(self, rect: tuple[int, int, int, int], border: QColor | None = None):
        self._geo = _FakeGeometry(*rect)
        self.border_color = border
        self.calls: list[str] = []
        self.on_event = None  # 工厂注入的事件回调（A 单击 / B 拖动）
        self.armed = "unset"  # set_armed 未被调用过的哨兵
        self.settle_calls: list[bool] = []  # set_settle 转发记录（A 触发器）

    def geometry(self) -> _FakeGeometry:
        return self._geo

    def show(self) -> None:
        self.calls.append("show")

    def hide(self) -> None:
        self.calls.append("hide")

    def close(self) -> None:
        self.calls.append("close")

    def deleteLater(self) -> None:
        self.calls.append("deleteLater")

    def move(self, x: int, y: int) -> None:
        self._geo = _FakeGeometry(x, y, self._geo.width(), self._geo.height())

    def set_armed(self, color: QColor | None) -> None:
        self.armed = color

    def set_settle(self, active: bool) -> None:
        self.settle_calls.append(active)


class _Factory:
    """stub 工厂：记录 kind/diameter，产出直径即尺寸的 stub 窗口。"""

    def __init__(self) -> None:
        self.kinds: list[tuple[str, int]] = []
        self.created: list[_StubWindow] = []

    def __call__(self, kind: str, diameter: int, on_event) -> _StubWindow:
        self.kinds.append((kind, diameter))
        window = _StubWindow((0, 0, diameter, diameter))
        window.on_event = on_event
        self.created.append(window)
        return window


def _make_controller(
    enable=True, locked=None, factory=None, trigger=None, user_hidden=False, aimer_count=1
):
    locked_windows = list(locked or [])
    controller = RemoteScreenshotController(
        enable=enable,
        diameter_a=100,
        diameter_b=100,
        locked_windows_provider=lambda: locked_windows,
        trigger=trigger,
        window_factory=factory,
        screen_center_provider=lambda: _CENTER,
        user_hidden=user_hidden,
        aimer_count=aimer_count,
    )
    return controller, locked_windows


# ---- rects_intersect：矩形相交判定（纯函数） ------------------------------------


def test_rects_intersect_overlapping_and_containing():
    assert rects_intersect((0, 0, 10, 10), (5, 5, 10, 10))
    assert rects_intersect((0, 0, 10, 10), (0, 0, 10, 10))  # 重合
    assert rects_intersect((0, 0, 20, 20), (5, 5, 3, 3))  # 包含


def test_rects_intersect_edge_touch_or_apart_not_intersect():
    assert not rects_intersect((0, 0, 10, 10), (10, 0, 10, 10))  # 仅贴边
    assert not rects_intersect((0, 0, 10, 10), (0, 10, 10, 10))
    assert not rects_intersect((0, 0, 10, 10), (20, 20, 5, 5))  # 相离


# ---- plan_arm_assignments：多瞄准器装填仲裁（纯函数） --------------------------


def _assign_one(b_rect, candidates, current):
    """单瞄准器便捷包装（与原 resolve_armed 调用形态等价）。"""
    return plan_arm_assignments([b_rect], candidates, [current])[0]


def test_arm_assignment_empty_or_no_hit_returns_none():
    assert _assign_one((0, 0, 10, 10), [], None) is None
    window = object()
    assert _assign_one((0, 0, 10, 10), [((50, 50, 10, 10), window)], None) is None


def test_arm_assignment_first_candidate_wins():
    first, second = object(), object()
    candidates = [((0, 0, 10, 10), first), ((5, 5, 10, 10), second)]
    assert _assign_one((0, 0, 10, 10), candidates, None) is first


def test_arm_assignment_current_stays_ignoring_others():
    """驻留语义（需求）：current 仍相交时不响应后续进入的区域。"""
    current, other = object(), object()
    candidates = [((0, 0, 10, 10), current), ((0, 0, 10, 10), other)]
    assert _assign_one((0, 0, 10, 10), candidates, current) is current


def test_arm_assignment_leave_then_enter_next_or_none():
    """离开驻留区域后允许进入下一个；全部离开恢复 None（圆形）。"""
    current, other = object(), object()
    candidates = [((0, 0, 10, 10), current), ((100, 100, 10, 10), other)]
    assert _assign_one((100, 100, 10, 10), candidates, current) is other
    assert _assign_one((200, 200, 10, 10), candidates, current) is None


def test_arm_assignment_stale_current_reselects():
    """current 不在候选（目标失效）→ 直接按锁定序重新选择。"""
    stale, active = object(), object()
    assert _assign_one((0, 0, 10, 10), [((0, 0, 10, 10), active)], stale) is active


def test_arm_assignment_multi_mutex_second_b_rejected():
    """同区域互斥：B1 已驻留区域 R，B2 悬停同一 R → B2 保持 None（先到先得）。"""
    region = object()
    candidates = [((0, 0, 10, 10), region)]
    result = plan_arm_assignments([(0, 0, 10, 10), (0, 0, 10, 10)], candidates, [region, None])
    assert result == [region, None]


def test_arm_assignment_multi_distinct_regions_both_armed():
    """两个 B 各自命中不同区域 → 各自装填（互不干扰）。"""
    red, blue = object(), object()
    candidates = [((0, 0, 10, 10), red), ((100, 100, 10, 10), blue)]
    result = plan_arm_assignments([(0, 0, 10, 10), (100, 100, 10, 10)], candidates, [None, None])
    assert result == [red, blue]


def test_arm_assignment_multi_release_frees_region_for_hovering_b():
    """释放联动：B1 离开区域后，悬停在该区域上的 B2 可抢占。"""
    region = object()
    candidates = [((0, 0, 10, 10), region)]
    # B1 已离开（不相交），B2 仍悬停 → 全量重估后 B2 装填
    result = plan_arm_assignments([(200, 200, 10, 10), (0, 0, 10, 10)], candidates, [region, None])
    assert result == [None, region]


def test_arm_assignment_multi_b_creation_order_breaks_tie():
    """两个 B 同时抢占同一空闲区域：按 B 创建序，B1 先得。"""
    region_a = object()
    candidates = [((0, 0, 10, 10), region_a)]
    result = plan_arm_assignments([(0, 0, 10, 10), (0, 0, 10, 10)], candidates, [None, None])
    assert result == [region_a, None]


# ---- 控制器：快捷键模式生命周期 --------------------------------------------------


def test_mode_on_creates_windows_once():
    factory = _Factory()
    controller, _ = _make_controller(factory=factory)
    controller.on_hotkey_mode_changed(True)
    assert factory.kinds == [("A", 100), ("B", 100)]
    a, b = factory.created
    assert a.calls == ["show"] and b.calls == ["show"]
    controller.on_hotkey_mode_changed(True)  # 幂等：重复通知不重建
    assert len(factory.created) == 2


def test_mode_on_places_windows_side_by_side():
    factory = _Factory()
    controller, _ = _make_controller(factory=factory)
    controller.on_hotkey_mode_changed(True)
    a, b = factory.created
    total = a.geometry().width() + INITIAL_GAP + b.geometry().width()
    assert a.geometry().x() == _CENTER[0] - total // 2
    assert b.geometry().x() == a.geometry().x() + a.geometry().width() + INITIAL_GAP
    assert a.geometry().y() == _CENTER[1] - a.geometry().height() // 2
    assert b.geometry().y() == _CENTER[1] - b.geometry().height() // 2


def test_mode_off_destroys_windows_idempotent():
    factory = _Factory()
    controller, _ = _make_controller(factory=factory)
    controller.on_hotkey_mode_changed(True)
    a, b = factory.created
    controller.on_hotkey_mode_changed(False)
    assert a.calls == ["show", "close", "deleteLater"]
    assert b.calls == ["show", "close", "deleteLater"]
    controller.on_hotkey_mode_changed(False)  # 幂等
    assert a.calls == ["show", "close", "deleteLater"]


def test_mode_off_without_create_is_safe():
    controller, _ = _make_controller()
    controller.on_hotkey_mode_changed(False)  # 未创建时 no-op，不抛异常
    controller.shutdown()


def test_enable_false_creates_nothing():
    factory = _Factory()
    controller, _ = _make_controller(enable=False, factory=factory)
    controller.on_hotkey_mode_changed(True)
    assert factory.created == []


# ---- 控制器：装填状态与触发分发 --------------------------------------------------


def test_arm_flow_and_trigger():
    factory = _Factory()
    red = QColor(255, 50, 50)
    locked_window = _StubWindow((100, 100, 300, 200), border=red)
    triggered: list[object] = []
    controller, _ = _make_controller(
        factory=factory, locked=[locked_window], trigger=triggered.append
    )
    controller.on_hotkey_mode_changed(True)
    a, b = factory.created
    b.on_event()  # B 尚未进入任何锁定区域：状态不变（不调 set_armed）
    assert b.armed == "unset"
    b.move(150, 150)  # B 拖进红色锁定区域
    b.on_event()
    assert b.armed == red  # 正方形形态，边框色 = 目标区域色
    a.on_event()  # A 单击 → trigger 收到按区域创建序的目标列表（len==1 由宿主委托单入口）
    assert triggered == [[locked_window]]


def test_trigger_without_arm_ignored():
    factory = _Factory()
    triggered: list[object] = []
    controller, _ = _make_controller(factory=factory, trigger=triggered.append)
    controller.on_hotkey_mode_changed(True)
    a, _b = factory.created
    a.on_event()  # 未装填：忽略截图翻译请求（需求），trigger 不被调用
    assert triggered == []


def test_arm_cleared_after_target_gone():
    """装填目标从锁定列表消失 → 解除装填恢复圆形。"""
    factory = _Factory()
    red = QColor(255, 50, 50)
    locked_window = _StubWindow((100, 100, 300, 200), border=red)
    controller, locked = _make_controller(factory=factory, locked=[locked_window])
    controller.on_hotkey_mode_changed(True)
    _a, b = factory.created
    b.move(150, 150)
    b.on_event()
    assert b.armed == red
    locked.clear()
    b.on_event()
    assert b.armed is None


# ---- 控制器：隐藏/恢复与 shutdown ------------------------------------------------


def test_hide_show_windows_roundtrip():
    factory = _Factory()
    controller, _ = _make_controller(factory=factory)
    controller.hide_windows()  # 未创建时 no-op
    controller.show_windows()
    controller.on_hotkey_mode_changed(True)
    a, b = factory.created
    controller.hide_windows()
    assert a.calls[-1] == "hide" and b.calls[-1] == "hide"
    controller.show_windows()
    assert a.calls[-1] == "show" and b.calls[-1] == "show"


def test_shutdown_destroys_windows_idempotent():
    factory = _Factory()
    controller, _ = _make_controller(factory=factory)
    controller.on_hotkey_mode_changed(True)
    a, _b = factory.created
    controller.shutdown()
    assert a.calls == ["show", "close", "deleteLater"]
    controller.shutdown()  # 幂等
    assert a.calls == ["show", "close", "deleteLater"]


# ---- 遥控器自动化集成：转发 / 接管 / 用户级显隐 --------------------------------


class _StubAutomation:
    """自动化控制器替身：记录转发事件，enabled 可测切换。"""

    def __init__(self) -> None:
        self.enabled = False
        self.armed_events: list[object] = []
        self.clicks: list[object] = []
        self.mode_events: list[bool] = []
        self.shutdowns = 0

    def on_armed_changed(self, window) -> None:
        self.armed_events.append(window)

    def on_trigger_clicked(self, window) -> None:
        self.clicks.append(window)

    def on_hotkey_mode_changed(self, enabled: bool) -> None:
        self.mode_events.append(enabled)

    def shutdown(self) -> None:
        self.shutdowns += 1


def test_trigger_forwarded_to_enabled_automation():
    """自动化开启：B 装填变化与 A 单击都转发给自动化控制器（不调宿主 trigger）。"""
    factory = _Factory()
    locked_window = _StubWindow((100, 100, 300, 200), border=QColor(255, 50, 50))
    triggered: list[object] = []
    controller, _ = _make_controller(
        factory=factory, locked=[locked_window], trigger=triggered.append
    )
    controller.on_hotkey_mode_changed(True)
    a, b = factory.created
    automation = _StubAutomation()
    controller.attach_automation(automation)
    automation.enabled = True
    b.move(150, 150)
    b.on_event()  # 装填 → on_armed_changed 转发
    assert automation.armed_events == [locked_window]
    a.on_event()  # A 单击 → 自动化接管（多瞄准器契约：目标列表，按区域创建序）
    assert automation.clicks == [[locked_window]]
    assert triggered == []


def test_trigger_stays_manual_when_automation_disabled():
    """自动化关闭：保留遥控截图原有单击功能（走宿主入口）。"""
    factory = _Factory()
    locked_window = _StubWindow((100, 100, 300, 200), border=QColor(255, 50, 50))
    triggered: list[object] = []
    controller, _ = _make_controller(
        factory=factory, locked=[locked_window], trigger=triggered.append
    )
    controller.on_hotkey_mode_changed(True)
    a, b = factory.created
    automation = _StubAutomation()
    controller.attach_automation(automation)  # enabled=False
    b.move(150, 150)
    b.on_event()
    a.on_event()
    assert triggered == [[locked_window]]
    assert automation.clicks == []


def test_set_trigger_settle_forwards_to_window_a_and_tolerates_absent():
    """停顿提示开关：转发给窗口 A 的 set_settle；窗口未生成时 no-op 不抛。"""
    factory = _Factory()
    controller, _ = _make_controller(factory=factory)
    controller.set_trigger_settle(True)  # 未生成：no-op（销毁竞态安全）
    controller.on_hotkey_mode_changed(True)
    a, _b = factory.created
    controller.set_trigger_settle(True)
    controller.set_trigger_settle(False)
    controller.set_trigger_settle(False)  # 幂等转发由窗口侧处理，转发层不拦截
    assert a.settle_calls == [True, False, False]
    controller.on_hotkey_mode_changed(False)  # 窗口销毁后再转发：no-op
    controller.set_trigger_settle(True)
    assert a.settle_calls == [True, False, False]


def test_mode_off_forwards_to_automation():
    factory = _Factory()
    controller, _ = _make_controller(factory=factory)
    controller.on_hotkey_mode_changed(True)
    automation = _StubAutomation()
    controller.attach_automation(automation)
    controller.on_hotkey_mode_changed(False)
    assert automation.mode_events == [False]  # 复位通知（决议 A3）


def test_shutdown_cascades_to_automation():
    factory = _Factory()
    controller, _ = _make_controller(factory=factory)
    controller.on_hotkey_mode_changed(True)
    automation = _StubAutomation()
    controller.attach_automation(automation)
    controller.shutdown()
    assert automation.shutdowns == 1


def test_windows_created_reflects_lifecycle():
    factory = _Factory()
    controller, _ = _make_controller(factory=factory)
    assert not controller.windows_created
    controller.on_hotkey_mode_changed(True)
    assert controller.windows_created
    controller.on_hotkey_mode_changed(False)
    assert not controller.windows_created


def test_user_hidden_hides_and_show_windows_respects():
    """「隐藏遥控器」后手动抓屏的 show_windows 不得把 A/B 放出来（用户态优先）。"""
    factory = _Factory()
    controller, _ = _make_controller(factory=factory)
    controller.on_hotkey_mode_changed(True)
    a, b = factory.created
    controller.set_user_hidden(True)
    assert controller.user_hidden
    assert a.calls[-1] == "hide" and b.calls[-1] == "hide"
    controller.show_windows()  # 模拟手动抓屏后的恢复
    assert a.calls[-1] == "hide" and b.calls[-1] == "hide"  # 尊重用户隐藏态
    controller.set_user_hidden(False)
    assert not controller.user_hidden
    assert a.calls[-1] == "show" and b.calls[-1] == "show"


# ---- 配置初值 remote_screenshot_hide：生成不自动显示与用户操作优先 --------------


def test_initial_user_hidden_true_skips_show_and_keeps_windows():
    """配置初值 true：进入快捷键模式生成 A/B 后不调 show（保持隐藏）。"""
    factory = _Factory()
    controller, _ = _make_controller(factory=factory, user_hidden=True)
    controller.on_hotkey_mode_changed(True)
    a, b = factory.created
    assert factory.kinds == [("A", 100), ("B", 100)]  # 窗口对象照常创建
    assert a.calls == [] and b.calls == []  # 未自动显示（无 show 调用）
    assert controller.user_hidden is True
    controller.show_windows()  # 抓屏恢复尊重用户级隐藏初值（不放出）
    assert a.calls == [] and b.calls == []
    controller.set_user_hidden(False)  # 「显示遥控器」菜单路径：放出
    assert a.calls == ["show"] and b.calls == ["show"]


def test_initial_user_hidden_false_keeps_legacy_auto_show():
    """配置初值 false（默认，含未配置的老配置文件）：既有行为不变，生成即显示。"""
    factory = _Factory()
    controller, _ = _make_controller(factory=factory, user_hidden=False)
    controller.on_hotkey_mode_changed(True)
    a, b = factory.created
    assert a.calls == ["show"] and b.calls == ["show"]
    assert controller.user_hidden is False


def test_user_operations_take_precedence_over_initial_config():
    """点击菜单后的显隐以用户操作为准：配置初值仅在构造时生效一次（跨重建）。"""
    factory = _Factory()
    controller, _ = _make_controller(factory=factory, user_hidden=True)
    controller.on_hotkey_mode_changed(True)
    controller.set_user_hidden(False)  # 「显示遥控器」：用户态改为显示
    a, b = factory.created
    assert a.calls == ["show"] and b.calls == ["show"]
    controller.on_hotkey_mode_changed(False)
    controller.on_hotkey_mode_changed(True)  # 重建：沿用最近用户态（显示）
    a2, b2 = factory.created[2:]
    assert a2.calls == ["show"] and b2.calls == ["show"]
    controller.set_user_hidden(True)  # 再次「隐藏遥控器」
    assert a2.calls == ["show", "hide"] and b2.calls == ["show", "hide"]
    controller.show_windows()  # 抓屏恢复不放出（尊重用户隐藏态）
    assert a2.calls == ["show", "hide"] and b2.calls == ["show", "hide"]


def _make_automation(controller):
    """与宿主同构的最小自动化控制器（显隐回调接遥控截图控制器）。"""
    from renpy_overlay.screenshot.remote_automation import RemoteAutomationController

    return RemoteAutomationController(
        interval=0.5,
        cache_size=3,
        has_windows=lambda: controller.windows_created,
        is_busy=lambda: False,
        display=lambda text: None,
        submit=lambda window, image, signature: True,
        notify=lambda text: None,
        suppress_frame=lambda window, suppressed: None,
        get_windows_hidden=lambda: controller.user_hidden,
        set_windows_hidden=controller.set_user_hidden,
    )


def test_initial_user_hidden_flows_to_automation_menu_state():
    """配置初值经控制器流入自动化控制器（右键菜单文案依据 remote_hidden）。"""
    hidden_controller, _ = _make_controller(factory=_Factory(), user_hidden=True)
    automation = _make_automation(hidden_controller)
    assert automation.remote_hidden is True  # 菜单初始「显示遥控器」
    hidden_controller.set_user_hidden(False)
    assert automation.remote_hidden is False  # 用户切换后文案「隐藏遥控器」

    default_controller, _ = _make_controller(factory=_Factory())
    assert _make_automation(default_controller).remote_hidden is False  # 默认初值


# ---- 显隐三态（需求：自动化截图前自动隐藏瞄准器 B，修订 A4 决议） ----------------


def test_resolve_window_visibility_three_states():
    """三态决策纯函数：全显示 / 仅瞄准器隐藏 / 全部隐藏（用户态优先）。"""
    assert resolve_window_visibility(False, False) == (True, True)
    assert resolve_window_visibility(False, True) == (True, False)  # A 保持可见兜底
    assert resolve_window_visibility(True, False) == (False, False)
    assert resolve_window_visibility(True, True) == (False, False)


def test_hide_arm_window_hides_only_b_and_idempotent():
    """需求三.1：自动化截图前仅隐藏 B，触发器 A 保持可见；幂等不重复 hide。"""
    factory = _Factory()
    controller, _ = _make_controller(factory=factory)
    controller.on_hotkey_mode_changed(True)
    a, b = factory.created
    controller.hide_arm_window()
    assert a.calls == ["show"]  # A 保持可见
    assert b.calls == ["show", "hide"]  # 仅 B 隐藏
    controller.hide_arm_window()  # 幂等：已是中间态时 no-op
    assert b.calls == ["show", "hide"]


def test_show_windows_in_arm_hidden_state_restores_only_a():
    """需求五.5：自动化隐藏 B 后不得自动恢复（防爆闪），抓屏恢复只放 A。"""
    factory = _Factory()
    controller, _ = _make_controller(factory=factory)
    controller.on_hotkey_mode_changed(True)
    a, b = factory.created
    controller.hide_arm_window()
    controller.hide_windows()  # 模拟手动抓屏前（双窗隐藏，不清除中间态）
    controller.show_windows()  # 抓屏后恢复：仅 A，B 不放出
    assert a.calls == ["show", "hide", "show"]
    assert b.calls == ["show", "hide", "hide"]  # hide_arm 与抓屏前各 hide 一次，未放出


def test_show_remote_clears_arm_hidden_and_shows_both():
    """需求四.1/四.3：「显示遥控器」全量显示并清除中间态（最多点击两次）。"""
    factory = _Factory()
    controller, _ = _make_controller(factory=factory)
    controller.on_hotkey_mode_changed(True)
    a, b = factory.created
    controller.hide_arm_window()  # 自动化中间态（仅 B 隐藏）
    controller.set_user_hidden(True)  # 「隐藏遥控器」：全部隐藏
    assert a.calls == ["show", "hide"]  # hide_arm 不动 A
    assert b.calls == ["show", "hide", "hide"]  # hide_arm 与抓屏前各 hide 一次
    controller.set_user_hidden(False)  # 「显示遥控器」：全部显示 + 清中间态
    assert a.calls == ["show", "hide", "show"]
    assert b.calls == ["show", "hide", "hide", "show"]
    controller.hide_windows()
    controller.show_windows()  # 中间态已清：抓屏恢复双窗
    assert b.calls[-1] == "show"


def test_arm_state_and_click_survive_arm_hidden():
    """需求三.3：隐藏 B 只影响显示——装填状态、命中判定与 A 单击兜底不变。"""
    factory = _Factory()
    red = QColor(255, 50, 50)
    locked_window = _StubWindow((100, 100, 300, 200), border=red)
    triggered: list[object] = []
    controller, _ = _make_controller(
        factory=factory, locked=[locked_window], trigger=triggered.append
    )
    controller.on_hotkey_mode_changed(True)
    a, b = factory.created
    b.move(150, 150)
    b.on_event()  # 装填
    assert b.armed == red
    controller.hide_arm_window()  # 自动化隐藏 B
    assert controller._armed_targets[0] is locked_window  # 装填状态不变
    b.on_event()  # B 隐藏期间状态重估（Qt 隐藏不破坏 geometry，驻留照常）
    assert b.armed == red
    a.on_event()  # A 单击兜底路径照常触发截图翻译
    assert triggered == [[locked_window]]


def test_mode_off_clears_arm_hidden_for_recreate():
    """模式退出复位自动化连带清除中间态：重建后显隐回到用户态决定。"""
    factory = _Factory()
    controller, _ = _make_controller(factory=factory)
    controller.on_hotkey_mode_changed(True)
    controller.hide_arm_window()
    controller.on_hotkey_mode_changed(False)
    controller.on_hotkey_mode_changed(True)
    a2, b2 = factory.created[2], factory.created[3]
    assert a2.calls == ["show"] and b2.calls == ["show"]  # 重建后全显示
    controller.hide_arm_window()
    assert b2.calls == ["show", "hide"]  # 中间态在重建后仍可正常置位


def test_user_hidden_true_blocks_show_windows_even_with_arm_hidden():
    """用户「隐藏遥控器」全隐藏态优先：抓屏恢复不放出任何窗口。"""
    factory = _Factory()
    controller, _ = _make_controller(factory=factory, user_hidden=True)
    controller.on_hotkey_mode_changed(True)
    a, b = factory.created
    controller.hide_arm_window()  # B 本就未显示：置中间态（hide 幂等无害）
    controller.show_windows()
    assert a.calls == [] and b.calls == ["hide"]
