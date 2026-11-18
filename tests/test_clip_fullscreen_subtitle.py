"""全屏字幕叠加单测（离线）：同名定位 / 命中同步 / 双路径 / 清理。

不依赖真实 SDL/PyAV：控制器注入假光栅化器与假标签（记录入参、返回
固定几何），不产真实像素；SubtitleLabel 仅 offscreen 构造不 show
（几何与显隐状态断言，不走真实绘制）；rasterize_subtitle 冒烟验证
像素尺寸与 dst 几何口径（offscreen QImage 绘制）。

覆盖（需求验收口径）：
- 同名 ASS 定位：存在 / 不存在 / 路径含中文与空格；
- 按播放毫秒命中条目：条目间隙、相邻边界（start 含 / end 不含）、
  seek 与步进后命中；
- 控制条让位与回落；光栅化失败降级为隐藏（不抛异常）；
- attach 模式文本直推标签、间隙清空；
- 退出全屏 reset 清理：快照清空 + 标签解绑 + 文本复位。
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from dataclasses import replace

import pytest
from PyQt6.QtWidgets import QApplication, QWidget

from renpy_overlay.video.clip.editing.subtitle import (
    SubtitleEntry,
    build_ass,
)
from renpy_overlay.video.clip.subtitle_overlay import (
    BAR_CLEARANCE_PX,
    MARGIN_BOTTOM_PX,
    FullscreenSubtitleController,
    RasterizedSubtitle,
    SubtitleLabel,
    SubtitleLayout,
    entry_at,
    find_same_name_ass,
    load_fullscreen_subtitle,
    rasterize_subtitle,
)

ENTRIES = [
    SubtitleEntry(1_000, 3_000, "第一句", "First"),
    SubtitleEntry(4_000, 6_000, "第二句", "Second"),
    SubtitleEntry(8_000, 10_000, "只有中文", ""),
]


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class _FakeRasterizer:
    """记录入参并返回固定几何的假光栅化器（离线；不产真实像素）。"""

    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[str, SubtitleLayout]] = []
        self.fail = fail

    def __call__(self, text: str, layout: SubtitleLayout) -> RasterizedSubtitle:
        self.calls.append((text, layout))
        if self.fail:
            raise RuntimeError("光栅化失败（假）")
        return RasterizedSubtitle(
            pixels=f"PIX:{text}".encode(),
            width=100,
            height=20,
            dst_x=(layout.video_w - 50) // 2,
            # dst_y 模拟真实几何（控制条让位上移），供控制器传播断言
            dst_y=max(
                0,
                layout.video_h
                - (BAR_CLEARANCE_PX if layout.bar_visible else MARGIN_BOTTOM_PX)
                - 10,
            ),
            dst_w=50,
            dst_h=10,
        )


class _FakeLabel:
    """记录文本与让位调用的假标签（离线；不构造真实控件）。"""

    def __init__(self) -> None:
        self.text: str | None = None
        self.bars: list[bool] = []

    def set_subtitle_text(self, text: str | None) -> None:
        self.text = text

    def set_bar_visible(self, visible: bool) -> None:
        self.bars.append(visible)


class TestFindSameNameAss:
    def test_same_dir_same_stem(self, tmp_path):
        video = tmp_path / "video.mp4"
        ass = tmp_path / "video.ass"
        video.write_bytes(b"v")
        ass.write_text("", encoding="utf-8")
        assert find_same_name_ass(str(video)) == ass

    def test_missing_returns_none(self, tmp_path):
        video = tmp_path / "video.mp4"
        video.write_bytes(b"v")
        assert find_same_name_ass(str(video)) is None

    def test_chinese_and_space_path(self, tmp_path):
        video = tmp_path / "我 的 视频.mp4"
        ass = tmp_path / "我 的 视频.ass"
        video.write_bytes(b"v")
        ass.write_text("", encoding="utf-8")
        assert find_same_name_ass(str(video)) == ass

    def test_multi_dot_name_keeps_stem(self, tmp_path):
        video = tmp_path / "episode.1.mp4"
        ass = tmp_path / "episode.1.ass"
        video.write_bytes(b"v")
        ass.write_text("", encoding="utf-8")
        assert find_same_name_ass(str(video)) == ass

    def test_unrelated_ass_not_matched(self, tmp_path):
        video = tmp_path / "video.mp4"
        (tmp_path / "other.ass").write_text("", encoding="utf-8")
        video.write_bytes(b"v")
        assert find_same_name_ass(str(video)) is None


class TestLoadFullscreenSubtitle:
    def _write_ass(self, tmp_path, entries):
        video = tmp_path / "video.mp4"
        video.write_bytes(b"v")
        (tmp_path / "video.ass").write_text(build_ass(entries), encoding="utf-8")
        return video

    def test_loads_sorted_entries(self, tmp_path):
        video = self._write_ass(tmp_path, [ENTRIES[1], ENTRIES[0]])
        loaded = load_fullscreen_subtitle(str(video))
        assert loaded == [ENTRIES[0], ENTRIES[1]]  # 按 start_ms 排序

    def test_missing_file_returns_empty(self, tmp_path):
        video = tmp_path / "video.mp4"
        video.write_bytes(b"v")
        assert load_fullscreen_subtitle(str(video)) == []

    def test_empty_ass_returns_empty(self, tmp_path):
        video = self._write_ass(tmp_path, [])
        assert load_fullscreen_subtitle(str(video)) == []

    def test_invalid_time_lines_skipped(self, tmp_path):
        video = self._write_ass(tmp_path, [ENTRIES[0]])
        path = video.with_suffix(".ass")
        path.write_text(
            path.read_text(encoding="utf-8") + "Dialogue: 0,垃圾,不合法,Default,,0,0,0,,坏块\n",
            encoding="utf-8",
        )
        assert load_fullscreen_subtitle(str(video)) == [ENTRIES[0]]


class TestEntryAt:
    def test_hit_inside_window(self):
        assert entry_at(ENTRIES, 1_500) is ENTRIES[0]
        assert entry_at(ENTRIES, 5_999) is ENTRIES[1]

    def test_gap_returns_none(self):
        assert entry_at(ENTRIES, 3_500) is None
        assert entry_at(ENTRIES, 7_000) is None

    def test_start_inclusive_end_exclusive(self):
        assert entry_at(ENTRIES, 1_000) is ENTRIES[0]  # start 含端
        assert entry_at(ENTRIES, 3_000) is None  # end 不含端（下一条 4s 起）

    def test_adjacent_entries_hit_later_at_shared_ms(self):
        adjacent = [
            SubtitleEntry(0, 2_000, "甲", "a"),
            SubtitleEntry(2_000, 4_000, "乙", "b"),
        ]
        assert entry_at(adjacent, 2_000) is adjacent[1]
        assert entry_at(adjacent, 1_999) is adjacent[0]

    @pytest.mark.parametrize(
        "position,expected_index",
        [
            (0, None),  # 首条字幕开始前
            (4_000, 1),  # 步进/seek 到 4s：命中第二句
            (5_000, 1),  # 步进 +1000ms 后仍在窗口内
            (8_000, 2),  # seek 到 8s：命中第三句
            (10_000, None),  # 末条 end 含端后不显示
        ],
    )
    def test_seek_and_step_hits(self, position, expected_index):
        hit = entry_at(ENTRIES, position)
        if expected_index is None:
            assert hit is None
        else:
            assert hit is ENTRIES[expected_index]

    def test_empty_entries(self):
        assert entry_at([], 1_000) is None

    def test_overlapping_takes_latest_start(self):
        overlap = [
            SubtitleEntry(0, 10_000, "长", "long"),
            SubtitleEntry(5_000, 6_000, "短", "short"),
        ]
        assert entry_at(overlap, 5_500) is overlap[1]
        assert entry_at(overlap, 6_500) is overlap[0]  # 短条结束后长条仍覆盖


class TestFullscreenSubtitleController:
    def _make(self, entries=ENTRIES, video_w=1920, video_h=1080, **kw):
        fake = _FakeRasterizer()
        ctrl = FullscreenSubtitleController(
            entries,
            video_w=video_w,
            video_h=video_h,
            rasterizer=fake,
            **kw,
        )
        return ctrl, fake

    def test_window_not_configured_hides_without_rasterize(self):
        """SDL rebind 未完成（窗口尺寸未知）：不显示也不光栅化。"""
        ctrl, fake = self._make()
        ctrl.update_position(1_500)  # 命中条目
        snap = ctrl.snapshot()
        assert snap is not None and snap.pixels is None
        assert fake.calls == []

    def test_hit_publishes_snapshot_with_layout(self):
        ctrl, fake = self._make()
        ctrl.configure_window(1920, 1080)
        ctrl.update_position(1_500)
        snap = ctrl.snapshot()
        assert snap is not None
        assert snap.pixels == "PIX:第一句\nFirst".encode()
        assert (snap.width, snap.height) == (100, 20)
        text, layout = fake.calls[-1]
        assert (snap.dst_x, snap.dst_y, snap.dst_w, snap.dst_h) == (
            935,
            layout.video_h - MARGIN_BOTTOM_PX - 10,
            50,
            10,
        )
        assert text == "第一句\nFirst"
        assert (layout.video_w, layout.video_h) == (1920, 1080)
        assert layout.bar_visible is False

    def test_same_entry_no_republish(self):
        """同一条目内逐帧推进零成本（不重光栅化、version 不变）。"""
        ctrl, fake = self._make()
        ctrl.configure_window(1920, 1080)
        ctrl.update_position(1_500)
        version = ctrl.snapshot().version
        ctrl.update_position(1_600)
        ctrl.update_position(2_900)
        assert ctrl.snapshot().version == version
        assert len(fake.calls) == 1

    def test_gap_publishes_hidden_snapshot(self):
        ctrl, fake = self._make()
        ctrl.configure_window(1920, 1080)
        ctrl.update_position(1_500)
        ctrl.update_position(3_500)  # 间隙
        snap = ctrl.snapshot()
        assert snap.pixels is None
        assert snap.version > 0

    def test_seek_switches_entry_with_new_version(self):
        ctrl, fake = self._make()
        ctrl.configure_window(1920, 1080)
        ctrl.update_position(1_500)
        v1 = ctrl.snapshot().version
        ctrl.update_position(4_500)  # 步进/seek 换条目
        snap = ctrl.snapshot()
        assert snap.pixels == "PIX:第二句\nSecond".encode()
        assert snap.version > v1
        assert fake.calls[-1][0] == "第二句\nSecond"

    def test_bar_visible_shifts_up_and_restores(self):
        ctrl, fake = self._make()
        ctrl.configure_window(1920, 1080)
        ctrl.update_position(1_500)
        dst_y0 = ctrl.snapshot().dst_y
        ctrl.set_bar_visible(True)
        text, layout = fake.calls[-1]
        assert layout.bar_visible is True
        dst_y1 = ctrl.snapshot().dst_y
        assert dst_y1 < dst_y0  # 控制条显示 → 字幕上移让位
        ctrl.set_bar_visible(False)
        assert ctrl.snapshot().dst_y == dst_y0  # 控制条隐藏 → 回落
        assert fake.calls[-1][1].bar_visible is False

    def test_bar_no_transition_no_republish(self):
        ctrl, fake = self._make()
        ctrl.configure_window(1920, 1080)
        ctrl.update_position(1_500)
        calls = len(fake.calls)
        ctrl.set_bar_visible(False)  # 已是隐藏态：无翻转不重发布
        assert len(fake.calls) == calls

    def test_attach_label_direct_push_and_gap_clears(self):
        ctrl, _ = self._make()
        label = _FakeLabel()
        ctrl.bind_label(label)
        ctrl.update_position(1_500)
        assert label.text == "第一句\nFirst"
        ctrl.update_position(3_500)  # 间隙 → 清空标签
        assert label.text is None
        ctrl.update_position(4_500)
        assert label.text == "第二句\nSecond"

    def test_attach_bar_routes_to_label(self):
        ctrl, _ = self._make()
        label = _FakeLabel()
        ctrl.bind_label(label)
        ctrl.set_bar_visible(True)
        ctrl.set_bar_visible(False)
        assert label.bars == [True, False]
        assert ctrl.snapshot() is None  # attach 模式不发布快照

    def test_reset_clears_state(self):
        """退出全屏清理：快照清空 + 标签解绑（推 None）+ 文本复位。"""
        ctrl, fake = self._make()
        ctrl.configure_window(1920, 1080)
        ctrl.update_position(1_500)
        assert ctrl.snapshot().pixels is not None
        label = _FakeLabel()
        ctrl.bind_label(label)
        ctrl.reset()
        assert ctrl.snapshot() is None
        assert label.text is None  # 标签被清空（嵌入播放无残留）
        ctrl.set_bar_visible(True)  # 解绑后不再路由到旧标签
        assert label.bars == []

    def test_rasterizer_failure_degrades_hidden(self):
        """绘制失败降级为隐藏快照（不抛异常、不影响调用方）。"""
        ctrl, _ = self._make()
        ctrl = FullscreenSubtitleController(
            ENTRIES,
            video_w=1920,
            video_h=1080,
            rasterizer=_FakeRasterizer(fail=True),
        )
        ctrl.configure_window(1920, 1080)
        ctrl.update_position(1_500)  # 不抛异常
        assert ctrl.snapshot() is not None
        assert ctrl.snapshot().pixels is None

    def test_empty_entries_never_publish_pixels(self):
        ctrl, fake = self._make(entries=[])
        ctrl.configure_window(1920, 1080)
        ctrl.update_position(1_500)
        assert ctrl.snapshot().pixels is None
        assert fake.calls == []

    def test_versions_strictly_increasing(self):
        ctrl, _ = self._make()
        ctrl.configure_window(1920, 1080)
        versions = [ctrl.snapshot().version]  # configure_window 即发布隐藏帧
        ctrl.update_position(1_500)
        versions.append(ctrl.snapshot().version)
        ctrl.update_position(3_500)  # 间隙
        versions.append(ctrl.snapshot().version)
        ctrl.set_bar_visible(True)
        versions.append(ctrl.snapshot().version)
        assert versions == sorted(set(versions))  # 严格递增且不重复


class TestRasterizeSubtitle:
    """真实光栅化冒烟（offscreen QImage 绘制；几何与字节口径）。"""

    def test_pixels_and_dst_geometry(self, qapp):
        layout = SubtitleLayout(1920, 1080, 1920, 1080, False)
        r = rasterize_subtitle("你好\nHello", layout)
        assert len(r.pixels) == r.width * r.height * 4  # RGBA8888 4 字节/像素
        assert 0 <= r.dst_x and r.dst_x + r.dst_w <= layout.video_w
        assert 0 <= r.dst_y and r.dst_y + r.dst_h <= layout.video_h

    def test_bar_visible_raises_dst(self, qapp):
        base = SubtitleLayout(1920, 1080, 1920, 1080, False)
        r0 = rasterize_subtitle("你好", base)
        r1 = rasterize_subtitle("你好", replace(base, bar_visible=True))
        assert r1.dst_y == r0.dst_y - BAR_CLEARANCE_PX  # 让位上移（不触钳零）

    def test_two_lines_render(self, qapp):
        layout = SubtitleLayout(1920, 1080, 1920, 1080, False)
        r = rasterize_subtitle("你好\nHello", layout)
        assert r.width > 0 and r.height > 0

    def test_invalid_layout_falls_back_scale_1(self, qapp):
        layout = SubtitleLayout(0, 0, 0, 0, False)
        r = rasterize_subtitle("你好", layout)
        assert r.dst_w > 0 and r.dst_h > 0  # 非法尺寸回退 scale=1 不崩溃


class TestSubtitleLabel:
    """attach 路径标签（offscreen 构造不 show；几何与显隐状态断言）。"""

    def _make(self, qapp, w=1000, h=600):
        parent = QWidget()
        parent.resize(w, h)
        label = SubtitleLabel(parent)
        return parent, label

    def test_initially_hidden_then_shows(self, qapp):
        _, label = self._make(qapp)
        assert label.isHidden()
        label.set_subtitle_text("第一句\nFirst")
        assert not label.isHidden()
        label.set_subtitle_text(None)
        assert label.isHidden()

    def test_bar_visible_moves_up_and_restores(self, qapp):
        _, label = self._make(qapp)
        label.set_subtitle_text("字幕")
        y0 = label.y()
        label.set_bar_visible(True)
        assert label.y() == y0 - BAR_CLEARANCE_PX  # 让位上移
        label.set_bar_visible(False)
        assert label.y() == y0  # 回落

    def test_bottom_margin_when_bar_hidden(self, qapp):
        parent, label = self._make(qapp)
        label.set_subtitle_text("字幕")
        assert label.y() + label.height() + MARGIN_BOTTOM_PX == parent.height()

    def test_horizontally_centered(self, qapp):
        parent, label = self._make(qapp)
        label.set_subtitle_text("居中字幕")
        center = label.x() + label.width() / 2
        assert abs(center - parent.width() / 2) <= 1

    def test_two_lines_taller_than_one(self, qapp):
        _, label = self._make(qapp)
        label.set_subtitle_text("一行")
        h1 = label.height()
        label.set_subtitle_text("一行\n两行")
        assert label.height() > h1

    def test_reposition_without_text_safe(self, qapp):
        _, label = self._make(qapp)
        label.reposition()  # 无文本：不变更几何不崩溃
        assert label.width() == 0 or label.isHidden()
