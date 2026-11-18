"""快捷菜单锚点窗口的离线验证（offscreen）：侧向定位纯函数 + 交互状态机。

需求（.raw_plans/future_右键快捷菜单_分离）：锁定态锚点单击松开即开合快捷
菜单（无双击延迟等待）、解锁态单击不动作、双击切换锁定/解锁、解锁态左键
按住拖动；菜单按锚点与屏幕边缘的距离自适应选边（紧贴锚点边缘、不可覆盖
锚点）。定位/图标尺寸为纯函数直接离线验证；窗口交互经合成 QMouseEvent 驱动
真实 QWidget（QT_QPA_PLATFORM=offscreen）。
"""

from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, QSize, Qt
from PyQt6.QtGui import QMouseEvent

from renpy_overlay import quick_menu_anchor as anchor_module
from renpy_overlay.quick_menu_anchor import (
    CLICK_MOVE_TOLERANCE,
    CLICK_SUPPRESS_SECONDS,
    CORNER_UNDERLAY_ALPHA,
    AnchorContextMenu,
    QuickMenuAnchorWindow,
    default_anchor_position,
    icon_size_for,
    is_anchor_reclick,
    menu_popup_position,
)

SCREEN = QRect(0, 0, 1920, 1080)
#: 合成事件的全局坐标偏移（与本地坐标保持固定差值，模拟屏幕上真实窗口位置）
_GLOBAL_OFFSET = 10_000


@pytest.fixture(scope="module")
def qapp():
    from PyQt6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _event(etype: QEvent.Type, x: int, y: int) -> QMouseEvent:
    """构造左键合成鼠标事件（global = local + 固定偏移）。"""
    return QMouseEvent(
        etype,
        QPointF(float(x), float(y)),
        QPointF(float(x + _GLOBAL_OFFSET), float(y + _GLOBAL_OFFSET)),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )


def _press(window: QuickMenuAnchorWindow, x: int, y: int) -> None:
    window.mousePressEvent(_event(QEvent.Type.MouseButtonPress, x, y))


def _release(window: QuickMenuAnchorWindow, x: int, y: int) -> None:
    window.mouseReleaseEvent(_event(QEvent.Type.MouseButtonRelease, x, y))


def _move(window: QuickMenuAnchorWindow, x: int, y: int) -> None:
    window.mouseMoveEvent(_event(QEvent.Type.MouseMove, x, y))


def _double_click(window: QuickMenuAnchorWindow, x: int, y: int) -> None:
    window.mouseDoubleClickEvent(_event(QEvent.Type.MouseButtonDblClick, x, y))


class _MenuHost:
    """宿主 stub：只实现 _open_menu_from_anchor 触碰的成员（不构造真实宿主）。"""

    def __init__(
        self,
        anchor: QuickMenuAnchorWindow,
        dismiss_offset: tuple[int, int] = (2, 0),
        record_dismiss: bool = True,
    ) -> None:
        self._menu_anchor = anchor
        self._context_menu_open = False
        self._dismiss_offset = dismiss_offset
        self._record_dismiss = record_dismiss
        self.reasserted = 0
        self._quick_menu = SimpleNamespace(show_context_menu=self._show_context_menu)

    def _show_context_menu(self, pos, popup_positioner=None, menu_factory=None):
        assert popup_positioner is not None
        menu = menu_factory()
        popup_positioner(menu)  # 只验证定位钩子可用（纯函数钳入屏幕）
        if self._record_dismiss:
            press = self._menu_anchor.last_click_press_global
            menu._record_outside_press(
                Qt.MouseButton.LeftButton,
                QPoint(-1, -1),
                QPoint(
                    press.x() + self._dismiss_offset[0],
                    press.y() + self._dismiss_offset[1],
                ),
            )
        return None

    def _anchor_screen_rect(self) -> QRect:
        return SCREEN

    def _reassert_topmost(self) -> None:
        self.reasserted += 1


# ---- 菜单侧向定位（纯函数） -----------------------------------------------------


def test_popup_right_side_when_fits():
    anchor = QRect(800, 500, 50, 50)
    pos = menu_popup_position(anchor, QSize(200, 300), SCREEN)
    assert pos.x() == anchor.right() + 1  # 右侧放得下：紧贴右缘
    assert pos.y() == anchor.top()  # 垂直与锚点顶对齐
    assert not QRect(pos, QSize(200, 300)).intersects(anchor)  # 不覆盖锚点


def test_popup_left_side_when_right_insufficient():
    anchor = QRect(1800, 500, 50, 50)  # 右侧剩余 70 < 菜单宽 200
    pos = menu_popup_position(anchor, QSize(200, 300), SCREEN)
    assert pos.x() == anchor.left() - 1 - 200  # 左侧放得下：紧贴左缘
    assert not QRect(pos, QSize(200, 300)).intersects(anchor)


def test_popup_clamped_to_side_with_more_space_when_neither_fits():
    anchor = QRect(950, 500, 50, 50)  # 右侧剩余 920 < 左侧剩余 950，均放不下
    pos = menu_popup_position(anchor, QSize(2000, 300), SCREEN)
    # 取剩余空间大的一侧（左侧）并钳入屏幕
    assert pos.x() == SCREEN.left()


def test_popup_vertical_clamped_to_screen_bottom():
    anchor = QRect(800, 1000, 50, 50)  # 锚点顶 + 菜单高 300 超出屏幕底
    pos = menu_popup_position(anchor, QSize(200, 300), SCREEN)
    assert pos.y() == SCREEN.bottom() + 1 - 300


def test_popup_vertical_clamped_to_screen_top():
    anchor = QRect(800, 0, 50, 50)
    pos = menu_popup_position(anchor, QSize(200, 1200), SCREEN)  # 菜单高于屏幕
    assert pos.y() == SCREEN.top()


def test_popup_at_left_screen_edge_opens_right():
    anchor = QRect(0, 500, 50, 50)  # 紧贴屏幕左缘：只能右侧
    pos = menu_popup_position(anchor, QSize(200, 300), SCREEN)
    assert pos.x() == anchor.right() + 1


# ---- 图标尺寸（纯函数） ---------------------------------------------------------


def test_icon_size_scales_with_diameter():
    assert icon_size_for(50) == 40
    assert icon_size_for(100) == 80
    assert icon_size_for(1) == 1  # 下限 1


def test_icon_rerendered_when_diameter_changes(qapp):
    window = QuickMenuAnchorWindow(50)
    assert window.width() == 50 and window.height() == 50
    if window._icon_pixmap is None:
        pytest.skip("QtSvg 不可用（图标降级为纯圆形底），跳过渲染断言")
    assert window._icon_pixmap.width() == icon_size_for(50)
    window.apply_layout(diameter=80, pos=(10, 20), locked=False)
    assert window.width() == 80 and window.height() == 80
    assert window._icon_pixmap.width() == icon_size_for(80)  # 随直径重渲染


# ---- layout 恢复入口 ------------------------------------------------------------


def test_apply_layout_applies_diameter_pos_locked(qapp):
    window = QuickMenuAnchorWindow(50)
    window.apply_layout(diameter=70, pos=(12, 34), locked=False)
    assert window.diameter == 70
    assert window.geometry().topLeft() == QPoint(12, 34)
    assert window.locked is False


def test_apply_layout_keeps_pos_when_none(qapp):
    window = QuickMenuAnchorWindow(50)
    window.move(QPoint(66, 88))
    window.apply_layout(diameter=50, pos=None, locked=True)
    assert window.geometry().topLeft() == QPoint(66, 88)  # 离屏回退语义：不移动
    assert window.locked is True


def test_default_anchor_position_centers_screen():
    center = SCREEN.center()
    assert default_anchor_position(SCREEN, 50) == QPoint(center.x() - 25, center.y() - 25)


# ---- 交互状态机（合成事件驱动真实 QWidget；单击松开即响应，无双击延迟） -----------


def test_default_locked_and_click_fires_immediately(qapp):
    """锁定态单击（位移在容差内）：松开立即触发菜单回调，无延迟定时器。"""
    calls: list[int] = []
    window = QuickMenuAnchorWindow(50, on_toggle_menu=lambda: calls.append(1))
    assert window.locked is True  # 默认锁定态
    _press(window, 25, 25)
    _release(window, 27, 23)  # 位移 2 ≤ 容差
    assert calls == [1]  # 松开即响应（release 调用栈内同步触发）


def test_unlocked_click_does_not_open_menu(qapp):
    """解锁态单击不动作（仅用于拖动摆放；与流式/截图窗惯例一致）。"""
    calls: list[int] = []
    window = QuickMenuAnchorWindow(50, on_toggle_menu=lambda: calls.append(1))
    window.toggle_lock()  # 解锁
    assert window.locked is False
    _press(window, 25, 25)
    _release(window, 25, 25)
    assert calls == []


def test_locked_move_over_tolerance_is_not_click(qapp):
    calls: list[int] = []
    window = QuickMenuAnchorWindow(50, on_toggle_menu=lambda: calls.append(1))
    _press(window, 25, 25)
    _release(window, 25 + CLICK_MOVE_TOLERANCE + 1, 25)
    assert calls == []  # 位移超容差：按住晃动不判定为单击


def test_locked_drag_does_not_move_window(qapp):
    window = QuickMenuAnchorWindow(50)
    origin = window.geometry().topLeft()
    _press(window, 25, 25)
    _move(window, 200, 200)
    _release(window, 200, 200)
    assert window.geometry().topLeft() == origin  # 锁定态拖动被禁用


def test_double_click_toggles_lock_without_menu_callback(qapp):
    """双击（DClick 事件）只切换锁定态，不触发菜单回调（兜底路径）。

    锁定态双击第二击被模态菜单吞掉，由宿主按菜单外第二击的位置/时刻判定
    （is_anchor_reclick）；本用例驱动 DClick 原生路径（解锁态双击、以及
    菜单未能打开等边缘时序）。
    """
    calls: list[int] = []
    window = QuickMenuAnchorWindow(50, on_toggle_menu=lambda: calls.append(1))
    assert window.locked is True
    _double_click(window, 25, 25)
    assert window.locked is False  # 双击切换为解锁
    assert calls == []  # DClick 不触发菜单回调
    _double_click(window, 25, 25)  # 再双击切回锁定
    assert window.locked is True
    assert calls == []


def test_unlocked_drag_moves_window_without_menu(qapp):
    """解锁态按住拖动（位移超容差）：只移动锚点，不触发菜单开合。"""
    calls: list[int] = []
    window = QuickMenuAnchorWindow(50, on_toggle_menu=lambda: calls.append(1))
    window.toggle_lock()  # 解锁
    origin = window.geometry().topLeft()
    _press(window, 25, 25)
    _move(window, 65, 45)
    _release(window, 65, 45)
    moved = window.geometry().topLeft()
    assert moved == QPoint(origin.x() + 40, origin.y() + 20)  # 保持抓取点整体移动
    assert calls == []  # 拖动结束不触发菜单


def test_click_jitter_under_tolerance_does_not_move_anchor(qapp):
    """解锁态单击手抖（≤容差）：死区内不移动锚点，也不弹菜单。"""
    calls: list[int] = []
    window = QuickMenuAnchorWindow(50, on_toggle_menu=lambda: calls.append(1))
    window.toggle_lock()
    origin = window.geometry().topLeft()
    _press(window, 25, 25)
    _move(window, 25 + CLICK_MOVE_TOLERANCE, 25 - CLICK_MOVE_TOLERANCE)
    _release(window, 25 + CLICK_MOVE_TOLERANCE, 25 - CLICK_MOVE_TOLERANCE)
    assert window.geometry().topLeft() == origin
    assert calls == []


def test_drag_crossing_threshold_moves_by_accumulated_delta(qapp):
    """越过死区那一帧按累计位移移动（抓取点与按下时一致，无额外偏移）。"""
    window = QuickMenuAnchorWindow(50)
    window.toggle_lock()
    origin = window.geometry().topLeft()
    _press(window, 25, 25)
    _move(window, 27, 27)  # 死区内：不移动
    assert window.geometry().topLeft() == origin
    _move(window, 65, 45)  # 越过阈值：按累计位移整体移动
    assert window.geometry().topLeft() == QPoint(origin.x() + 40, origin.y() + 20)
    _release(window, 65, 45)


def test_locked_click_records_press_for_reclick_detection(qapp):
    """锁定态单击记录按下位置/时刻，供宿主判定菜单外第二击。"""
    calls: list[int] = []
    window = QuickMenuAnchorWindow(50, on_toggle_menu=lambda: calls.append(1))
    _press(window, 25, 25)
    _release(window, 25, 25)
    assert calls == [1]
    assert window.last_click_press_global == QPoint(25 + _GLOBAL_OFFSET, 25 + _GLOBAL_OFFSET)
    assert window.last_click_press_monotonic is not None


def test_double_click_clears_last_click_record(qapp):
    """双击（切锁）后清空单击记录，避免宿主复用陈旧判定起点。"""
    window = QuickMenuAnchorWindow(50)
    _press(window, 25, 25)
    _release(window, 25, 25)
    assert window.last_click_press_global is not None
    _double_click(window, 25, 25)
    assert window.last_click_press_global is None
    assert window.last_click_press_monotonic is None


def test_double_click_suppresses_click_within_window(qapp, monkeypatch):
    """双击后 CLICK_SUPPRESS_SECONDS 内的单击被吞掉（双击余波/三击）。"""
    clock = [1000.0]
    monkeypatch.setattr(anchor_module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    calls: list[int] = []
    window = QuickMenuAnchorWindow(50, on_toggle_menu=lambda: calls.append(1))
    _double_click(window, 25, 25)  # 解锁（置抑制窗）
    _double_click(window, 25, 25)  # 重新锁定（置抑制窗）
    assert window.locked is True
    clock[0] += CLICK_SUPPRESS_SECONDS / 2.0
    _press(window, 25, 25)
    _release(window, 25, 25)
    assert calls == []  # 抑制窗内不弹菜单
    clock[0] += CLICK_SUPPRESS_SECONDS
    _press(window, 25, 25)
    _release(window, 25, 25)
    assert calls == [1]  # 抑制窗结束后恢复


def test_apply_layout_clears_press_and_suppression(qapp):
    """layout 恢复入口清掉按压/抑制残留（启动时无陈旧单击状态）。"""
    window = QuickMenuAnchorWindow(50)
    _press(window, 25, 25)
    window.suppress_clicks(1.0)
    window.apply_layout(diameter=50, pos=None, locked=True)
    assert window._press_global is None
    assert window._press_monotonic is None
    assert window._suppress_click_until == 0.0


# ---- 菜单外第二击判定（纯函数 + 菜单记录器） ---------------------------------


def test_reclick_hits_same_position_within_interval():
    press = QPoint(100, 200)
    assert is_anchor_reclick(QPoint(103, 198), 0.2, press, 0.0, 500)
    # 边界：位移与时间均刚好等于阈值仍算命中
    assert is_anchor_reclick(QPoint(104, 204), 0.5, press, 0.0, 500)


def test_reclick_rejects_position_over_tolerance():
    assert not is_anchor_reclick(QPoint(105, 200), 0.2, QPoint(100, 200), 0.0, 500)


def test_reclick_rejects_time_over_interval():
    assert not is_anchor_reclick(QPoint(100, 200), 0.501, QPoint(100, 200), 0.0, 500)


def test_reclick_rejects_missing_or_reversed_clock():
    press = QPoint(100, 200)
    assert not is_anchor_reclick(None, 0.1, press, 0.0, 500)
    assert not is_anchor_reclick(press, None, press, 0.0, 500)
    assert not is_anchor_reclick(press, 0.1, None, 0.0, 500)
    assert not is_anchor_reclick(press, 0.1, press, None, 500)
    assert not is_anchor_reclick(press, 0.0, press, 0.1, 500)  # 时间倒序


def test_menu_dismiss_without_mouse_press_never_toggles():
    """Esc 关闭（无鼠标外点记录）不构成第二击。"""
    assert not is_anchor_reclick(None, None, QPoint(100, 200), 0.0, 500)


def test_anchor_menu_records_outside_left_press(qapp):
    menu = AnchorContextMenu()
    menu.resize(200, 300)
    assert menu._record_outside_press(
        Qt.MouseButton.LeftButton, QPoint(300, 300), QPoint(10300, 10300), now=5.0
    )
    assert menu.dismiss_global == QPoint(10300, 10300)
    assert menu.dismiss_monotonic == 5.0
    # 仅首次：后续按下不覆盖
    assert not menu._record_outside_press(
        Qt.MouseButton.LeftButton, QPoint(300, 300), QPoint(1, 1), now=6.0
    )


def test_anchor_menu_ignores_inside_and_non_left(qapp):
    menu = AnchorContextMenu()
    menu.resize(200, 300)
    assert not menu._record_outside_press(
        Qt.MouseButton.LeftButton, QPoint(10, 10), QPoint(10010, 10010), now=5.0
    )
    assert not menu._record_outside_press(
        Qt.MouseButton.RightButton, QPoint(300, 300), QPoint(10300, 10300), now=5.0
    )
    assert menu.dismiss_global is None


# ---- 宿主接线（stub host：工厂注入 + 第二击判定 + 抑制） -----------------------


def test_host_open_menu_toggles_lock_on_anchor_reclick(qapp, monkeypatch):
    """菜单外第二击落在锚点同位置且在双击窗口内：宿主切锁并置抑制窗。"""
    from renpy_overlay.stream import host_core as host_core_module

    monkeypatch.setattr(host_core_module.win32api, "double_click_time_ms", lambda: 10_000)
    anchor = QuickMenuAnchorWindow(50)
    _press(anchor, 25, 25)
    _release(anchor, 25, 25)  # 锁定态单击：记录按下位置/时刻
    host = _MenuHost(anchor)
    host_core_module.StreamOverlayCore._open_menu_from_anchor(host)
    assert anchor.locked is False  # 同位置第二击 → 切换为解锁
    assert anchor._suppress_click_until > 0.0  # 双击余波抑制已置位
    assert host._context_menu_open is False
    assert host.reasserted == 1


def test_host_open_menu_ignores_outside_and_escape_dismiss(qapp, monkeypatch):
    """点屏幕别处/ Esc（无鼠标外点记录）关闭菜单：不切锁。"""
    from renpy_overlay.stream import host_core as host_core_module

    monkeypatch.setattr(host_core_module.win32api, "double_click_time_ms", lambda: 10_000)
    for offset, record in (((100, 0), True), ((0, 0), False)):
        anchor = QuickMenuAnchorWindow(50)
        _press(anchor, 25, 25)
        _release(anchor, 25, 25)
        host = _MenuHost(anchor, dismiss_offset=offset, record_dismiss=record)
        host_core_module.StreamOverlayCore._open_menu_from_anchor(host)
        assert anchor.locked is True  # 保持锁定
        assert host.reasserted == 1


# ---- 命中测试不穿透（需求：窗口内不可出现完全透明的区域） ------------------------


def test_corner_underlay_alpha_is_positive():
    # alpha=0 像素在 layered window 上命中穿透（mouse_lock_window 实测结论），
    # 全窗垫底层必须至少 1，保证圆形四角也可点击
    assert CORNER_UNDERLAY_ALPHA >= 1
