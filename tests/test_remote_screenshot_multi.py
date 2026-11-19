"""遥控截图多瞄准器控制器的离线验证（stub 注入，不构造真实 QWidget）。

覆盖：A + B×n 生成与一排摆放、各瞄准器独立装填、同区域互斥（后到保持
圆形）、释放联动重估、失效目标触发时回收、批量触发按区域创建序、
隐藏/恢复与托盘清单的批量语义。单瞄准器（count=1）既有行为见
tests/test_remote_screenshot.py。
"""

from __future__ import annotations

import pytest
from PyQt6.QtCore import QCoreApplication
from PyQt6.QtGui import QColor

from renpy_overlay.screenshot.remote_screenshot import (
    INITIAL_GAP,
    RemoteScreenshotController,
)

#: 摆放参照点（注入的屏幕中心源返回值，与单瞄准器测试一致）
_CENTER = (800, 450)
RED = QColor(255, 50, 50)
BLUE = QColor(50, 80, 255)


@pytest.fixture(scope="module", autouse=True)
def _qt_core_app():
    """控制器不构造真实 QWidget：无显示环境下用 QCoreApplication 兜底。"""
    app = QCoreApplication.instance()
    if app is None:
        app = QCoreApplication([])
    yield app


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
        self.armed: object = "unset"  # set_armed 未被调用过的哨兵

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


def _make_controller(locked=None, factory=None, trigger=None, aimer_count=1):
    locked_windows = list(locked or [])
    controller = RemoteScreenshotController(
        enable=True,
        diameter_a=100,
        diameter_b=100,
        locked_windows_provider=lambda: locked_windows,
        trigger=trigger,
        window_factory=factory,
        screen_center_provider=lambda: _CENTER,
        user_hidden=False,
        aimer_count=aimer_count,
    )
    return controller, locked_windows


# ---- 生成与摆放 ------------------------------------------------------------------


def test_multi_aimer_windows_created_and_placed_in_row():
    """aimer_count=3：A + B×3 依序创建并水平一排摆放（INITIAL_GAP 间隔）。"""
    factory = _Factory()
    controller, _ = _make_controller(factory=factory, aimer_count=3)
    controller.on_hotkey_mode_changed(True)
    assert factory.kinds == [("A", 100), ("B", 100), ("B", 100), ("B", 100)]
    a, b1, b2, b3 = factory.created
    assert a.calls == ["show"] and all(b.calls == ["show"] for b in (b1, b2, b3))
    windows = [a, b1, b2, b3]
    xs = [w.geometry().x() for w in windows]
    assert xs[0] == _CENTER[0] - (100 * 4 + INITIAL_GAP * 3) // 2
    for index in range(1, 4):
        assert xs[index] == xs[index - 1] + 100 + INITIAL_GAP
    assert all(w.geometry().y() == _CENTER[1] - 50 for w in windows)
    controller.on_hotkey_mode_changed(False)
    assert all(w.calls[-2:] == ["close", "deleteLater"] for w in windows)


def test_multi_aimer_managed_windows_order_a_then_bs():
    """托盘快照清单：A 先全部 B 后（创建序）；未生成时为空。"""
    factory = _Factory()
    controller, _ = _make_controller(factory=factory, aimer_count=2)
    assert controller.managed_windows() == []
    controller.on_hotkey_mode_changed(True)
    a, b1, b2 = factory.created
    assert controller.managed_windows() == [a, b1, b2]


# ---- 装填互斥与触发分发 -----------------------------------------------------------


def test_multi_aimer_two_regions_trigger_passes_creation_order():
    """两瞄准器各自装填不同区域：A 单击 → trigger 收到按区域创建序的列表。"""
    factory = _Factory()
    red = _StubWindow((100, 100, 300, 200), border=RED)
    blue = _StubWindow((500, 100, 300, 200), border=BLUE)
    triggered: list[object] = []
    controller, _ = _make_controller(
        locked=[red, blue], trigger=triggered.append, factory=factory, aimer_count=2
    )
    controller.on_hotkey_mode_changed(True)
    a, b1, b2 = factory.created
    b1.move(150, 150)  # B1 拖进红色区域（创建序 0）
    b1.on_event()
    b2.move(550, 150)  # B2 拖进蓝色区域（创建序 1）
    b2.on_event()
    assert b1.armed == RED
    assert b2.armed == BLUE
    a.on_event()  # A 单击 → 批量触发（创建序）
    assert triggered == [[red, blue]]


def test_multi_aimer_same_region_mutex_second_stays_circular():
    """同区域互斥：B1 先装填，B2 拖入同一区域保持圆形；触发只含已装填区域。"""
    factory = _Factory()
    red = _StubWindow((100, 100, 300, 200), border=RED)
    triggered: list[object] = []
    controller, _ = _make_controller(
        locked=[red], trigger=triggered.append, factory=factory, aimer_count=2
    )
    controller.on_hotkey_mode_changed(True)
    a, b1, b2 = factory.created
    b1.move(150, 150)
    b1.on_event()
    assert b1.armed == RED
    b2.move(150, 150)  # B2 悬停同一区域（已被 B1 占用）
    b2.on_event()
    assert b2.armed == "unset"  # 装填态未变化：不调 set_armed（保持默认圆形）
    assert controller._armed_targets == [red, None]  # 控制器态：B2 未装填（先到先得）
    a.on_event()
    assert triggered == [[red]]  # 仅 B1 的装填目标参与触发


def test_multi_aimer_release_frees_region_for_hovering_b():
    """释放联动：拖拽回调触发全量重估，B1 离开后悬停中的 B2 立即抢占。"""
    factory = _Factory()
    red = _StubWindow((100, 100, 300, 200), border=RED)
    controller, _ = _make_controller(locked=[red], factory=factory, aimer_count=2)
    controller.on_hotkey_mode_changed(True)
    _a, b1, b2 = factory.created
    b1.move(150, 150)
    b1.on_event()
    b2.move(150, 150)  # B2 悬停同区域：被拒（互斥）
    b2.on_event()
    assert b2.armed == "unset"
    b1.move(900, 900)  # B1 离开（重估回调）：全量仲裁
    b1.on_event()
    assert b1.armed is None  # B1 解除装填恢复圆形
    assert b2.armed == RED  # B2 悬停中，全量重估立即抢占已释放的区域
    assert controller._armed_targets == [None, red]


def test_multi_aimer_stale_target_recycled_on_trigger():
    """装填目标销毁：触发时就地回收（恢复圆形），批量仅含存活目标。"""
    factory = _Factory()
    red = _StubWindow((100, 100, 300, 200), border=RED)
    blue = _StubWindow((500, 100, 300, 200), border=BLUE)
    triggered: list[object] = []
    controller, locked = _make_controller(
        locked=[red, blue], trigger=triggered.append, factory=factory, aimer_count=2
    )
    controller.on_hotkey_mode_changed(True)
    a, b1, b2 = factory.created
    b1.move(150, 150)
    b1.on_event()
    b2.move(550, 150)
    b2.on_event()
    locked.remove(red)  # 红色区域窗口销毁（从锁定列表消失）
    a.on_event()  # 触发：失效目标就地回收，批量仅含蓝色区域
    assert triggered == [[blue]]
    assert b1.armed is None  # 红色区域的瞄准器已恢复圆形


def test_multi_aimer_automation_disabled_manual_trigger_order_by_creation():
    """自动化关闭：触发列表按区域创建序（与锁定列表顺序一致，与 B 下标无关）。"""
    factory = _Factory()
    red = _StubWindow((100, 100, 300, 200), border=RED)
    blue = _StubWindow((500, 100, 300, 200), border=BLUE)
    triggered: list[object] = []
    controller, _ = _make_controller(
        locked=[blue, red], trigger=triggered.append, factory=factory, aimer_count=2
    )
    controller.on_hotkey_mode_changed(True)
    a, b1, b2 = factory.created
    b1.move(150, 150)  # 红色（锁定列表第 2 个 = 创建序 1）
    b1.on_event()
    b2.move(550, 150)  # 蓝色（创建序 0）
    b2.on_event()
    a.on_event()
    # 蓝色先创建 → 触发列表按区域创建序（蓝在前），与 B 下标顺序无关
    assert triggered == [[blue, red]]


# ---- 显隐批量语义 ------------------------------------------------------------------


def test_multi_aimer_hide_arm_hides_all_b_and_show_respects_state():
    """自动化隐藏瞄准器：全部 B 隐藏、A 保持可见；显隐三态语义不变。"""
    factory = _Factory()
    controller, _ = _make_controller(factory=factory, aimer_count=3)
    controller.on_hotkey_mode_changed(True)
    a, b1, b2, b3 = factory.created
    controller.hide_arm_window()
    assert a.calls == ["show"]
    assert all(b.calls == ["show", "hide"] for b in (b1, b2, b3))
    controller.hide_arm_window()  # 幂等
    assert all(b.calls == ["show", "hide"] for b in (b1, b2, b3))
    controller.show_windows()  # 中间态下抓屏恢复：仅 A
    assert a.calls == ["show", "show"]
    assert all(b.calls == ["show", "hide"] for b in (b1, b2, b3))


def test_multi_aimer_capture_hide_windows_hides_all():
    """手动抓屏前 hide_windows：A 与全部 B 都隐藏。"""
    factory = _Factory()
    controller, _ = _make_controller(factory=factory, aimer_count=2)
    controller.on_hotkey_mode_changed(True)
    a, b1, b2 = factory.created
    controller.hide_windows()
    assert a.calls == ["show", "hide"]
    assert b1.calls == ["show", "hide"] and b2.calls == ["show", "hide"]
