"""快捷菜单锚点窗口的离线验证（offscreen）：侧向定位纯函数 + 交互状态机。

需求（.raw_plans/future_右键快捷菜单_分离）：锚点初始为解锁态（可左键按住
拖动摆放，单击不动作）；双击切为锁定态后单击松开即开合快捷菜单（无双击
延迟等待）、再双击切回解锁；菜单按锚点与屏幕边缘的距离自适应选边（紧贴
锚点边缘、不可覆盖锚点）。定位/图标尺寸为纯函数直接离线验证；窗口交互经
合成 QMouseEvent 驱动真实 QWidget（QT_QPA_PLATFORM=offscreen）。
"""

from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, QSize, Qt
from PyQt6.QtGui import QEnterEvent, QMouseEvent

from renpy_overlay import quick_menu_anchor as anchor_module
from renpy_overlay.quick_menu_anchor import (
    ACTION_HIDE,
    ACTION_SHOW,
    AUTO_HIDE_AFTER_SECONDS,
    AUTO_HIDE_POLL_INTERVAL_MS,
    CLICK_MOVE_TOLERANCE,
    CLICK_SUPPRESS_SECONDS,
    CORNER_UNDERLAY_ALPHA,
    AnchorAutoHidePolicy,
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


def test_apply_layout_omitted_locked_falls_back_to_unlocked(qapp):
    """apply_layout 的 locked 缺省值与新初始态一致（解锁）。"""
    window = QuickMenuAnchorWindow(50)
    window.apply_layout(diameter=50, locked=True)
    window.apply_layout(diameter=50)  # 省略 locked：回到缺省解锁态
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


def test_default_unlocked_click_does_not_open_menu(qapp):
    """初始解锁态（新默认）：单击不动作（仅用于拖动摆放，与流式/截图窗惯例一致）。"""
    calls: list[int] = []
    window = QuickMenuAnchorWindow(50, on_toggle_menu=lambda: calls.append(1))
    assert window.locked is False  # 默认解锁态
    _press(window, 25, 25)
    _release(window, 25, 25)
    assert calls == []


def test_locked_click_fires_immediately(qapp):
    """锁定态单击（位移在容差内）：松开立即触发菜单回调，无延迟定时器。"""
    calls: list[int] = []
    window = QuickMenuAnchorWindow(50, on_toggle_menu=lambda: calls.append(1))
    window.apply_layout(diameter=50, locked=True)  # 显式进入锁定态
    assert window.locked is True
    _press(window, 25, 25)
    _release(window, 27, 23)  # 位移 2 ≤ 容差
    assert calls == [1]  # 松开即响应（release 调用栈内同步触发）


def test_locked_move_over_tolerance_is_not_click(qapp):
    calls: list[int] = []
    window = QuickMenuAnchorWindow(50, on_toggle_menu=lambda: calls.append(1))
    window.apply_layout(diameter=50, locked=True)
    _press(window, 25, 25)
    _release(window, 25 + CLICK_MOVE_TOLERANCE + 1, 25)
    assert calls == []  # 位移超容差：按住晃动不判定为单击


def test_locked_drag_does_not_move_window(qapp):
    window = QuickMenuAnchorWindow(50)
    window.apply_layout(diameter=50, locked=True)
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
    assert window.locked is False  # 初始解锁态
    _double_click(window, 25, 25)
    assert window.locked is True  # 双击切换为锁定
    assert calls == []  # DClick 不触发菜单回调
    _double_click(window, 25, 25)  # 再双击切回解锁
    assert window.locked is False
    assert calls == []


def test_unlocked_drag_moves_window_without_menu(qapp):
    """解锁态（初始态）按住拖动（位移超容差）：只移动锚点，不触发菜单开合。"""
    calls: list[int] = []
    window = QuickMenuAnchorWindow(50, on_toggle_menu=lambda: calls.append(1))
    assert window.locked is False  # 初始即解锁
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
    assert window.locked is False  # 初始即解锁
    origin = window.geometry().topLeft()
    _press(window, 25, 25)
    _move(window, 25 + CLICK_MOVE_TOLERANCE, 25 - CLICK_MOVE_TOLERANCE)
    _release(window, 25 + CLICK_MOVE_TOLERANCE, 25 - CLICK_MOVE_TOLERANCE)
    assert window.geometry().topLeft() == origin
    assert calls == []


def test_drag_crossing_threshold_moves_by_accumulated_delta(qapp):
    """越过死区那一帧按累计位移移动（抓取点与按下时一致，无额外偏移）。"""
    window = QuickMenuAnchorWindow(50)
    assert window.locked is False  # 初始即解锁（可拖动）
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
    window.apply_layout(diameter=50, locked=True)
    _press(window, 25, 25)
    _release(window, 25, 25)
    assert calls == [1]
    assert window.last_click_press_global == QPoint(25 + _GLOBAL_OFFSET, 25 + _GLOBAL_OFFSET)
    assert window.last_click_press_monotonic is not None


def test_double_click_clears_last_click_record(qapp):
    """双击（切锁）后清空单击记录，避免宿主复用陈旧判定起点。"""
    window = QuickMenuAnchorWindow(50)
    window.apply_layout(diameter=50, locked=True)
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
    window.apply_layout(diameter=50, locked=True)  # 起始锁定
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
    anchor.apply_layout(diameter=50, locked=True)  # 锁定态单击才会记录（双击判定起点）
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
        anchor.apply_layout(diameter=50, locked=True)
        _press(anchor, 25, 25)
        _release(anchor, 25, 25)
        host = _MenuHost(anchor, dismiss_offset=offset, record_dismiss=record)
        host_core_module.StreamOverlayCore._open_menu_from_anchor(host)
        assert anchor.locked is True  # 保持锁定
        assert host.reasserted == 1


def test_host_open_menu_pauses_anchor_auto_hide(qapp, monkeypatch):
    """宿主菜单打开期间暂停锚点自动隐藏，关闭（finally）后恢复重算。"""
    from renpy_overlay.stream import host_core as host_core_module

    monkeypatch.setattr(host_core_module.win32api, "double_click_time_ms", lambda: 10_000)
    anchor = QuickMenuAnchorWindow(50)
    anchor.apply_layout(diameter=50, locked=True)
    _press(anchor, 25, 25)
    _release(anchor, 25, 25)
    host = _MenuHost(anchor)
    calls: list[str] = []
    monkeypatch.setattr(anchor, "suspend_auto_hide", lambda: calls.append("suspend"))
    monkeypatch.setattr(anchor, "resume_auto_hide", lambda: calls.append("resume"))
    host_core_module.StreamOverlayCore._open_menu_from_anchor(host)
    assert calls == ["suspend", "resume"]  # exec 前暂停，finally 恢复（与是否切锁无关）


# ---- 命中测试不穿透（需求：窗口内不可出现完全透明的区域） ------------------------


def test_corner_underlay_alpha_is_positive():
    # alpha=0 像素在 layered window 上命中穿透（mouse_lock_window 实测结论），
    # 全窗垫底层必须至少 1，保证圆形四角也可点击
    assert CORNER_UNDERLAY_ALPHA >= 1


# ---- 锁定态自动隐藏：纯状态机（时钟/位置注入，无 Qt） -------------------------


def test_auto_hide_policy_hides_after_full_leave():
    """持续离开满 3 秒才隐藏：刚离开仅起算，未满限时不动。"""
    policy = AnchorAutoHidePolicy()
    assert policy.poll(inside=True, now=0.0) is None  # 在窗内：无动作
    assert policy.poll(inside=False, now=1.0) is None  # 刚离开：仅起算计时
    assert policy.poll(inside=False, now=1.0 + AUTO_HIDE_AFTER_SECONDS - 0.1) is None
    assert policy.poll(inside=False, now=1.0 + AUTO_HIDE_AFTER_SECONDS) == ACTION_HIDE
    assert policy.visible is False


def test_auto_hide_policy_enter_within_window_cancels_and_resets():
    """3 秒内返回取消计时；再离开从新时刻起算（不累加提前隐藏）。"""
    policy = AnchorAutoHidePolicy()
    policy.poll(inside=False, now=0.0)  # 起算
    assert policy.poll(inside=True, now=2.0) is None  # 3 秒内进入：取消
    assert policy.poll(inside=False, now=5.0) is None  # 再离开：重新起算
    assert policy.poll(inside=False, now=7.9) is None  # 距新起点未满 3 秒
    assert policy.poll(inside=False, now=8.0) == ACTION_HIDE  # 新起点 + 3.0


def test_auto_hide_policy_show_immediately_after_hidden():
    """隐藏后光标进入范围：立即恢复显示（无需点击）；仍在外则继续等待。"""
    policy = AnchorAutoHidePolicy()
    policy.poll(inside=False, now=0.0)
    assert policy.poll(inside=False, now=AUTO_HIDE_AFTER_SECONDS) == ACTION_HIDE
    assert policy.poll(inside=False, now=100.0) is None  # 隐藏且仍在外：等待进入
    assert policy.poll(inside=True, now=100.1) == ACTION_SHOW  # 进入：立即显示
    assert policy.visible is True


def test_auto_hide_policy_unlocked_never_hides():
    """解锁态（可拖动）恒显示：光标在外多久都不隐藏；隐藏态切解锁立即显示。"""
    policy = AnchorAutoHidePolicy()
    policy.set_locked(False, inside=False, now=0.0)
    for now in (1.0, 5.0, 100.0):
        assert policy.poll(inside=False, now=now) is None
        assert policy.visible is True
    policy = AnchorAutoHidePolicy()
    policy.poll(inside=False, now=0.0)
    assert policy.poll(inside=False, now=AUTO_HIDE_AFTER_SECONDS) == ACTION_HIDE
    assert policy.set_locked(False, inside=False, now=3.0) == ACTION_SHOW  # 切解锁：显示
    assert policy.visible is True


def test_auto_hide_policy_lock_switch_resets():
    """锁定/解锁切换重置计时：旧计时清空，锁定后从切换时刻重算。"""
    policy = AnchorAutoHidePolicy()
    policy.poll(inside=False, now=0.0)  # 锁定态计时中
    policy.set_locked(False, inside=False, now=1.0)  # 解锁：清计时
    policy.set_locked(True, inside=False, now=10.0)  # 重新锁定：从 10.0 起算
    assert policy.poll(inside=False, now=12.9) is None
    assert policy.poll(inside=False, now=13.0) == ACTION_HIDE


def test_auto_hide_policy_suspend_resume():
    """暂停期（右键菜单打开）光标在外也不隐藏；恢复按当前位置重算起点。"""
    policy = AnchorAutoHidePolicy()
    policy.poll(inside=False, now=0.0)
    assert policy.suspend() is None  # 本来就显示：仅取消计时
    assert policy.suspended is True
    for now in (1.0, 10.0):  # 模拟鼠标停在菜单上（＝锚点外）
        assert policy.poll(inside=False, now=now) is None
        assert policy.visible is True
    assert policy.resume(inside=False, now=20.0) is None  # 恢复：重新起算
    assert policy.suspended is False
    assert policy.poll(inside=False, now=22.9) is None
    assert policy.poll(inside=False, now=23.0) == ACTION_HIDE
    # 暂停时已处隐藏态（异常时序）：强制显示（菜单必须配得上锚点可见）
    policy = AnchorAutoHidePolicy()
    policy.poll(inside=False, now=0.0)
    assert policy.poll(inside=False, now=AUTO_HIDE_AFTER_SECONDS) == ACTION_HIDE
    assert policy.suspend() == ACTION_SHOW


def test_auto_hide_policy_reset_clears_everything():
    """全量重置（apply_layout 等外部入口）：显示/计时/暂停全部归零。"""
    policy = AnchorAutoHidePolicy()
    policy.poll(inside=False, now=0.0)
    assert policy.poll(inside=False, now=AUTO_HIDE_AFTER_SECONDS) == ACTION_HIDE
    policy.suspend()
    policy.reset()
    assert policy.visible is True
    assert policy.suspended is False
    assert policy.poll(inside=False, now=3.0) is None  # 重置后重新起算（无遗留）
    assert policy.poll(inside=False, now=6.0) == ACTION_HIDE


# ---- 锁定态自动隐藏：窗口级（offscreen + 注入定时器/光标/时钟） ------------------


class _StubAutoHideTimer:
    """QTimer 替身（timer_factory 注入）：记录启停与间隔，on_tick 手动触发。"""

    def __init__(self) -> None:
        self.interval_ms: int | None = None
        self.on_tick = None
        self.started = 0
        self.running = False

    def start(self) -> None:
        self.started += 1
        self.running = True

    def stop(self) -> None:
        self.running = False


def _make_auto_hide_anchor(locked: bool = True):
    """带注入定时器/光标的锚点：返回 (window, timer, cursor_box)。

    ``locked`` 缺省 True：自动隐藏只在锁定态生效，故需锁定态用例在此显式
    进入锁定（新窗口初始为解锁态）；经 apply_layout 同步状态机且不启动计时
    （计时由各用例冻结的注入时钟起算）。

    cursor_box 单元素列表：改 cursor_box[0] 模拟光标移动；默认在窗外
    （offscreen 无真实光标，QCursor.pos 读数不可控）。
    """
    timer = _StubAutoHideTimer()

    def factory(interval_ms: int, on_tick) -> _StubAutoHideTimer:
        timer.interval_ms = interval_ms
        timer.on_tick = on_tick
        return timer

    cursor_box = [QPoint(-9999, -9999)]
    window = QuickMenuAnchorWindow(50, timer_factory=factory, cursor_pos=lambda: cursor_box[0])
    window.move(QPoint(1000, 1000))  # 固定几何：进出判定不依赖默认位置
    if locked:
        window.apply_layout(diameter=50, pos=None, locked=True)
    return window, timer, cursor_box


def _set_cursor(window: QuickMenuAnchorWindow, cursor_box: list, inside: bool) -> None:
    """把注入光标置于窗口几何中心 / 窗外。"""
    center = window.geometry().center()
    cursor_box[0] = center if inside else QPoint(center.x() + 9999, center.y())


def _freeze_clock(monkeypatch, start: float = 1000.0) -> list:
    """替换 anchor_module.time 为可控时钟（窗口层 tick 读 monotonic）。"""
    clock = [start]
    monkeypatch.setattr(anchor_module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    return clock


def test_auto_hide_window_default_unlocked_syncs_policy(qapp, monkeypatch):
    """构造默认态（解锁）必须同步自动隐藏状态机：恒显示、不计时。"""
    window, timer, cursor_box = _make_auto_hide_anchor(locked=False)
    clock = _freeze_clock(monkeypatch)
    window.show()
    assert window.locked is False
    assert window._auto_hide._locked is False  # 构造期传入值与初始锁定态一致
    _set_cursor(window, cursor_box, False)
    clock[0] += 100.0
    timer.on_tick()
    assert window.isVisible()  # 解锁态不计时隐藏（不闪烁/不误隐藏）


def test_apply_layout_syncs_auto_hide_lock_state(qapp, monkeypatch):
    """apply_layout 恢复的锁定态必须写回状态机，否则自动隐藏按构造初值失效。"""
    window, timer, cursor_box = _make_auto_hide_anchor(locked=False)
    clock = _freeze_clock(monkeypatch)
    window.show()
    _set_cursor(window, cursor_box, False)
    clock[0] += 100.0
    timer.on_tick()
    assert window.isVisible()  # 初始解锁：不隐藏
    window.apply_layout(diameter=50, pos=None, locked=True)
    assert window._auto_hide._locked is True  # 状态机同步为锁定
    clock[0] += AUTO_HIDE_AFTER_SECONDS
    timer.on_tick()  # 首次发现离开：仅起算
    assert window.isVisible()
    clock[0] += AUTO_HIDE_AFTER_SECONDS
    timer.on_tick()
    assert not window.isVisible()  # 锁定态自动隐藏已生效
    window.apply_layout(diameter=50, pos=None, locked=False)
    window.show()  # apply_layout 不负责显示（宿主路径窗口本就可见）
    clock[0] += 100.0
    timer.on_tick()
    assert window.isVisible()  # 切回解锁：恒显示


def test_auto_hide_window_hides_after_full_leave(qapp, monkeypatch):
    """锁定态：持续离开满 3 秒才隐藏；隐藏后轮询不停（进入唤醒依赖它）。"""
    window, timer, cursor_box = _make_auto_hide_anchor()
    clock = _freeze_clock(monkeypatch)
    window.show()
    assert timer.running and timer.interval_ms == AUTO_HIDE_POLL_INTERVAL_MS
    _set_cursor(window, cursor_box, True)
    timer.on_tick()
    assert window.isVisible()
    _set_cursor(window, cursor_box, False)
    timer.on_tick()  # 刚离开：仅起算，不立即隐藏
    assert window.isVisible()
    clock[0] += AUTO_HIDE_AFTER_SECONDS - 0.1
    timer.on_tick()  # 未满 3 秒
    assert window.isVisible()
    clock[0] += 0.1
    timer.on_tick()  # 满 3 秒：隐藏
    assert not window.isVisible()
    assert timer.running  # 隐藏不停轮询：靠它检测进入唤醒


def test_auto_hide_window_return_within_window_keeps_visible(qapp, monkeypatch):
    """3 秒内返回窗内：不隐藏；此后一直在窗内无论多久都不隐藏。"""
    window, timer, cursor_box = _make_auto_hide_anchor()
    clock = _freeze_clock(monkeypatch)
    window.show()
    _set_cursor(window, cursor_box, False)
    timer.on_tick()  # 离开起算
    clock[0] += 2.0
    _set_cursor(window, cursor_box, True)
    timer.on_tick()  # 3 秒内返回：取消
    clock[0] += 10.0
    timer.on_tick()
    assert window.isVisible()


def test_auto_hide_window_enter_after_hidden_shows_immediately(qapp, monkeypatch):
    """隐藏后光标进入范围：单次轮询即恢复显示（无需点击/等待）。"""
    window, timer, cursor_box = _make_auto_hide_anchor()
    clock = _freeze_clock(monkeypatch)
    window.show()
    _set_cursor(window, cursor_box, False)
    timer.on_tick()
    clock[0] += AUTO_HIDE_AFTER_SECONDS
    timer.on_tick()
    assert not window.isVisible()
    _set_cursor(window, cursor_box, True)
    timer.on_tick()
    assert window.isVisible()
    clock[0] += 10.0
    timer.on_tick()
    assert window.isVisible()  # 显示后在窗内：不计时


def test_auto_hide_window_repeated_leave_enter_resets(qapp, monkeypatch):
    """反复离开/进入：计时以最近一次离开起算，不累加导致提前隐藏。"""
    window, timer, cursor_box = _make_auto_hide_anchor()
    clock = _freeze_clock(monkeypatch)
    window.show()
    for _ in range(3):  # 每轮离开 2.5s（<3s）后返回，总 7.5s > 3s 仍未隐藏
        _set_cursor(window, cursor_box, False)
        clock[0] += 2.5
        timer.on_tick()
        assert window.isVisible()
        _set_cursor(window, cursor_box, True)
        clock[0] += 0.1
        timer.on_tick()
    _set_cursor(window, cursor_box, False)
    timer.on_tick()  # 最后一次离开：重新起算
    clock[0] += AUTO_HIDE_AFTER_SECONDS
    timer.on_tick()  # 连续离开满 3 秒才隐藏
    assert not window.isVisible()


def test_auto_hide_window_unlocked_never_hides(qapp, monkeypatch):
    """解锁态（可拖动）：光标在外多久都不隐藏（仅锁定态生效）。"""
    window, timer, cursor_box = _make_auto_hide_anchor()
    clock = _freeze_clock(monkeypatch)
    window.show()
    window.toggle_lock()  # 解锁
    assert window.locked is False
    _set_cursor(window, cursor_box, False)
    clock[0] += 100.0
    timer.on_tick()
    assert window.isVisible()


def test_auto_hide_window_lock_toggle_resets(qapp, monkeypatch):
    """锁定/解锁切换重置：解锁立即显示，重新锁定后从切换时刻起算。"""
    window, timer, cursor_box = _make_auto_hide_anchor()
    clock = _freeze_clock(monkeypatch)
    window.show()
    _set_cursor(window, cursor_box, False)
    timer.on_tick()  # 锁定态计时中
    clock[0] += 1.0
    _double_click(window, 25, 25)  # 解锁（光标在窗外也立即显示并清计时）
    assert window.locked is False
    assert window.isVisible()
    clock[0] += 10.0
    timer.on_tick()  # 解锁态在外不隐藏
    assert window.isVisible()
    _double_click(window, 25, 25)  # 重新锁定：从此刻起算
    assert window.locked is True
    clock[0] += AUTO_HIDE_AFTER_SECONDS - 0.1
    timer.on_tick()
    assert window.isVisible()
    clock[0] += 0.1
    timer.on_tick()
    assert not window.isVisible()


def test_auto_hide_window_apply_layout_resets(qapp, monkeypatch):
    """apply_layout（布局恢复）重算计时：不遗留旧计时导致误隐藏。"""
    window, timer, cursor_box = _make_auto_hide_anchor()
    clock = _freeze_clock(monkeypatch)
    window.show()
    _set_cursor(window, cursor_box, False)
    timer.on_tick()  # 计时中
    clock[0] += 1.0
    window.apply_layout(diameter=50, pos=None, locked=True)
    clock[0] += AUTO_HIDE_AFTER_SECONDS
    timer.on_tick()  # 重置后重新起算：此刻刚发现离开
    assert window.isVisible()
    clock[0] += AUTO_HIDE_AFTER_SECONDS
    timer.on_tick()  # 重算后再满 3 秒才隐藏
    assert not window.isVisible()


def test_auto_hide_window_close_stops_polling(qapp, monkeypatch):
    """close（退出/close_all 路径）停止轮询：销毁后不再改状态。"""
    window, timer, cursor_box = _make_auto_hide_anchor()
    clock = _freeze_clock(monkeypatch)
    window.show()
    assert timer.running
    window.close()
    assert not timer.running  # 轮询已停止
    clock[0] += 10.0
    _set_cursor(window, cursor_box, False)
    timer.on_tick()  # close 后替身手动触发：守卫挡住，不再起算
    assert window._auto_hide._leave_since is None


def test_auto_hide_window_show_starts_polling_once(qapp):
    """轮询随首次显示启动；hide/show（自动隐藏路径）不重复启动。"""
    window, timer, _ = _make_auto_hide_anchor()
    window.show()
    assert timer.started == 1
    window.hide()
    window.show()  # 自动显示回窗：不重启轮询
    assert timer.started == 1


def test_auto_hide_window_enter_event_shows_after_hidden(qapp, monkeypatch):
    """隐藏态直接 enterEvent（Qt 合成进入事件）：立即显示，不依赖轮询。"""
    window, timer, cursor_box = _make_auto_hide_anchor()
    clock = _freeze_clock(monkeypatch)
    window.show()
    _set_cursor(window, cursor_box, False)
    timer.on_tick()
    clock[0] += AUTO_HIDE_AFTER_SECONDS
    timer.on_tick()
    assert not window.isVisible()
    # PyQt6 的 enterEvent 签名为 QEnterEvent（Qt 合成进入事件也走同一路径）
    enter = QEnterEvent(QPointF(25, 25), QPointF(25, 25), QPointF(25, 25))
    window.enterEvent(enter)
    assert window.isVisible()
