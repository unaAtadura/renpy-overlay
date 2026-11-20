"""正文窗「行首色块 + 文本」多区域汇总上屏的离线验证。

覆盖：区域文本压平纯函数（``flatten_region_text``）、批量 token 计划
（``plan_batch_tokens``）、BodyWindow 的 token 排版（色块占位/行首强制
换行/``_stream_text`` 重建）、count=1 纯文本路径快照对比（``feed_text``
零行为变化）、style=2 变体的整段冲刷。不构造真实显示窗口（QApplication
仅提供字体度量；宿主以空对象注入，鼠标事件路径不在此测试范围）。
"""

from __future__ import annotations

import pytest
from PyQt6.QtGui import QColor

from renpy_overlay.stream.text_logic import flatten_region_text, plan_batch_tokens
from renpy_overlay.stream.visual import BLOCK_SIDE_RATIO
from renpy_overlay.stream.windows import BODY_MARGIN, BodyWindow
from renpy_overlay.stream.windows_style2 import Style2BodyWindow

RED = QColor(255, 50, 50)
BLUE = QColor(50, 80, 255)


@pytest.fixture(scope="module")
def qapp():
    from PyQt6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _make_body(cls=BodyWindow):
    """构造正文窗（宿主以空对象注入：排版路径不触碰宿主回调）。"""
    return cls(18, 1.15, object(), "#FFFFFF")


def _drain(window) -> None:
    """手动清空待显示队列（等价打字机节拍全部消化完毕）。"""
    while window._pending:
        window._append_token(window._pending.pop(0))


def test_body_is_typing_reflects_pending_queue(qapp):
    """上屏队列就绪判定：待显示 token 未消化完时 is_typing=True。"""
    window = _make_body()
    window.begin_stream()
    window.feed_text("你好")
    assert window.is_typing is True
    _drain(window)
    assert window.is_typing is False


def test_body_is_following_reflects_review_state(qapp):
    """用户滚轮回看（_follow=False）时 is_following=False，队列应延后上屏。"""
    window = _make_body()
    assert window.is_following is True
    window._follow = False
    assert window.is_following is False


def test_style2_body_is_never_typing(qapp):
    """style=2 无打字机队列：feed_text 后仍 is_typing=False。"""
    window = _make_body(Style2BodyWindow)
    window.begin_stream()
    window.feed_text("你好")
    assert window.is_typing is False


# ---- flatten_region_text：区域译文压平（纯函数） -------------------------------


def test_flatten_region_text_strips_and_flattens_newlines():
    assert flatten_region_text("  你好。\r\n下一句\n") == "你好。 下一句"
    assert flatten_region_text("带\r内嵌\n换行") == "带 内嵌 换行"
    assert flatten_region_text("无换行") == "无换行"
    assert flatten_region_text("  \n ") == ""


def test_flatten_region_text_preserves_inner_spaces():
    assert flatten_region_text("Hello world") == "Hello world"


# ---- plan_batch_tokens：批量 token 计划（纯函数） -------------------------------


def test_plan_batch_tokens_structure_in_creation_order():
    tokens = plan_batch_tokens([(RED, "甲"), (BLUE, "乙")])
    assert tokens == [
        ("block", RED),
        "甲",
        ("block", BLUE),
        "乙",
    ]  # 各区域以色块 token 开头；文本为压平后的字符序列


def test_plan_batch_tokens_empty_region_text_keeps_block():
    """空文本区域保留色块 token（宿主层已替换为占位文案，此处防御）。"""
    tokens = plan_batch_tokens([(RED, "  ")])
    assert tokens == [("block", RED)]


# ---- BodyWindow：token 排版与色块登记 ------------------------------------------


def test_feed_segments_layout_row_blocks_and_stream_text(qapp):
    window = _make_body()
    window.begin_stream()
    window.feed_segments([(RED, "第一区"), (BLUE, "second")])
    _drain(window)
    # 各区域各占一行：行号 0/1 各登记一个色块
    assert window._row_blocks == {0: RED, 1: BLUE}
    # 首个字形 x = 边距 + 块宽 + 空格间隔（版式预留）
    side, gap = window._block_metrics()
    first_glyph = window._glyphs[0]
    assert first_glyph.x == BODY_MARGIN + side + gap
    # 「捕获」数据源为压平纯文本（区域间换行，不含色块）
    assert window.stream_text == "第一区\nsecond"
    # 第二区字形全部落在第 1 行
    rows = {glyph.row for glyph in window._glyphs}
    assert rows == {0, 1}


def test_feed_segments_append_without_begin_stream_joins_newline(qapp):
    """wave 渐进追加：已有内容时再次 feed_segments 自动以换行衔接。"""
    window = _make_body()
    window.begin_stream()
    window.feed_segments([(RED, "甲区")])
    _drain(window)
    window.feed_segments([(BLUE, "乙区")])
    _drain(window)
    assert window.stream_text == "甲区\n乙区"
    assert window._row_blocks == {0: RED, 1: BLUE}


def test_block_token_forces_newline_when_line_nonempty(qapp):
    """块 token 上屏时当前行非空 → 先换行（色块只出现在行首）。"""
    window = _make_body()
    window.begin_stream()
    window.feed_text("纯文本前缀")
    _drain(window)
    window.feed_segments([(RED, "随后区域")])
    _drain(window)
    assert window._row_blocks == {1: RED}  # 色块登记在第 1 行（换行后）
    region_glyphs = [g for g in window._glyphs if g.row == 1]
    side, gap = window._block_metrics()
    assert region_glyphs[0].x == BODY_MARGIN + side + gap


def test_feed_text_single_region_snapshot_unchanged(qapp):
    """count=1 回归快照：feed_text 纯文本路径零变化（无色块登记）。"""
    window = _make_body()
    window.begin_stream()
    window.feed_text("你好\n世界")
    _drain(window)
    assert window._row_blocks == {}
    assert [g.ch for g in window._glyphs] == ["你", "好", "世", "界"]
    assert window.stream_text == "你好\n世界"
    assert [g.row for g in window._glyphs] == [0, 0, 1, 1]


def test_block_metrics_derived_from_font_metrics(qapp):
    window = _make_body()
    side, gap = window._block_metrics()
    assert side == max(1.0, round(window.fm.height() * BLOCK_SIDE_RATIO))
    assert gap == window.fm.horizontalAdvance(" ")


def test_clear_resets_row_blocks(qapp):
    window = _make_body()
    window.begin_stream()
    window.feed_segments([(RED, "内容")])
    _drain(window)
    window.clear()
    assert window._row_blocks == {}
    assert window.stream_text == ""
    assert window._glyphs == []


# ---- Style2BodyWindow：整段冲刷口径 --------------------------------------------


def test_style2_feed_segments_flushes_immediately(qapp):
    """style=2 无逐字节拍：feed_segments 后待显示队列恒空（一次性成型）。"""
    window = _make_body(Style2BodyWindow)
    window.begin_stream()
    window.feed_segments([(RED, "甲"), (BLUE, "乙")])
    assert window._pending == []
    assert window._row_blocks == {0: RED, 1: BLUE}
    assert window.stream_text == "甲\n乙"


def test_style2_feed_text_plain_path_unchanged(qapp):
    """style=2 纯文本路径零变化（不产生色块登记）。"""
    window = _make_body(Style2BodyWindow)
    window.begin_stream()
    window.feed_text("纯文本")
    assert window._row_blocks == {}
    assert [g.ch for g in window._glyphs] == ["纯", "文", "本"]
