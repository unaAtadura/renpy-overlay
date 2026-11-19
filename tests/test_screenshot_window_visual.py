"""截图窗口边缘检测与色板/上限的离线验证（不实例化 QWidget）。"""

from __future__ import annotations

from types import SimpleNamespace

from PyQt6.QtCore import QPoint

from renpy_overlay.layout import MAX_SCREENSHOT_WINDOWS
from renpy_overlay.screenshot.window import FRAME_COLORS
from renpy_overlay.screenshot.window_visual import EDGE_THRESHOLD, edge_at

# ---- 色板与上限（12 色单一事实来源钉住） ---------------------------------------


def test_frame_colors_palette_and_limit_single_source():
    """12 色按创建序钉住（RGB 为准）；颜色数 = 布局/菜单上限单一事实来源。"""
    assert MAX_SCREENSHOT_WINDOWS == 12
    assert len(FRAME_COLORS) == MAX_SCREENSHOT_WINDOWS
    expected = [
        (227, 35, 34),  # 红   #E32322
        (234, 98, 31),  # 红橙 #EA621F
        (241, 142, 28),  # 橙   #F18E1C
        (253, 198, 11),  # 橙黄 #FDC60B
        (244, 229, 0),  # 黄   #F4E500
        (140, 187, 38),  # 黄绿 #8CBB26
        (0, 142, 91),  # 绿   #008E5B
        (6, 150, 187),  # 蓝绿 #0696BB
        (42, 113, 176),  # 蓝   #2A71B0
        (68, 78, 153),  # 蓝紫 #444E99
        (112, 56, 137),  # 紫   #703889
        (196, 3, 125),  # 紫红 #C4037D
    ]
    assert [color.getRgb()[:3] for color in FRAME_COLORS] == expected


def test_quick_menu_window_cap_matches_layout_constant():
    """菜单/窗口池上限与 layout 常量同源（避免两处硬编码漂移）。"""
    from renpy_overlay import quick_menu

    assert quick_menu.MAX_WINDOWS == MAX_SCREENSHOT_WINDOWS


def _widget(width: int, height: int):
    """duck-typed 替身：edge_at 只依赖 width()/height()。"""
    return SimpleNamespace(width=lambda: width, height=lambda: height)


def test_center_is_not_edge():
    widget = _widget(300, 200)
    assert edge_at(widget, QPoint(150, 100)) is None


def test_four_cardinal_edges():
    widget = _widget(300, 200)
    assert edge_at(widget, QPoint(150, 2)) == "n"
    assert edge_at(widget, QPoint(150, 197)) == "s"
    assert edge_at(widget, QPoint(2, 100)) == "w"
    assert edge_at(widget, QPoint(297, 100)) == "e"


def test_four_corner_edges():
    widget = _widget(300, 200)
    assert edge_at(widget, QPoint(2, 2)) == "nw"
    assert edge_at(widget, QPoint(297, 2)) == "ne"
    assert edge_at(widget, QPoint(2, 197)) == "sw"
    assert edge_at(widget, QPoint(297, 197)) == "se"


def test_threshold_precedence_corner_over_edge():
    widget = _widget(300, 200)
    # 同时满足 top+left 时返回角（nw），而不是先扫到的边
    assert edge_at(widget, QPoint(1, 1)) == "nw"
    assert edge_at(widget, QPoint(298, 198)) == "se"


def test_dynamic_threshold_shrinks_for_small_windows():
    widget = _widget(80, 60)  # 短边 60 → 阈值 = min(14, 9) = 9
    assert EDGE_THRESHOLD == 14
    assert edge_at(widget, QPoint(10, 30)) is None  # 10 >= 9：不在边缘区
    assert edge_at(widget, QPoint(5, 30)) == "w"  # 5 < 9：命中边缘
