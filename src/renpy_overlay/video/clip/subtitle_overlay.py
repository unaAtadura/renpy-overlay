"""全屏播放的 ASS 字幕叠加：自动加载 + 逐帧同步 + 双路径渲染。

进入全屏时按「当前视频」查找同目录同名 ``.ass``（X.mp4 → X.ass）自动
加载（:func:`find_same_name_ass` / :func:`load_fullscreen_subtitle`），
文件不存在/读取失败/空条目静默降级（仅 logger 一条提示，不弹窗、不
阻塞进入全屏）；每次进入全屏都重新查找，不沿用上一个视频的字幕。

同步方式：剪辑主窗口把引擎 ``position_changed``（每上屏一帧触发，
seek/步进/拖动后随目标帧上屏即时回报）转发给
:meth:`FullscreenSubtitleController.update_position`，按
``start_ms <= ms < end_ms`` 命中当前条目（:func:`entry_at`）——播放、
暂停、拖动进度条、步退/步进、长按连发 seek 后字幕始终与上屏帧一致。

渲染分双路径（与全屏渲染路径一一对应）：

- **SDL 独立全屏**（FullscreenOverlay 路径）：主线程 Qt 光栅化文字为
  RGBA8888 字节（:func:`rasterize_subtitle`），经不可变
  :class:`SubtitleSnapshot` 跨线程投递；渲染线程在 ``_upload_and_present``
  内上传 ``SDL_PIXELFORMAT_ABGR8888`` 纹理并 RenderCopy 叠加——SDL
  纹理的创建与使用全部限定渲染线程（线程纪律见 renderer_sdl2 注释），
  像素字节为不可变 bytes，主线程只生产、渲染线程只消费。
- **Qt attach 回退**（FullscreenPlayer 路径）：控制器直接驱动
  :class:`SubtitleLabel`（画布上的原生子控件，Qt 自绘描边文本），
  全程主线程，不经 SDL。

控制条让位：底部悬浮控制条显示时字幕上移 :data:`BAR_CLEARANCE_PX`，
隐藏后回落；SDL 路径经快照重发布 + 渲染器 request_repaint，暂停态
也能及时让位。

退出全屏：控制器 :meth:`FullscreenSubtitleController.reset` 解绑标签、
清文本与快照，渲染器侧字幕纹理随 rebind teardown 销毁——嵌入播放
无字幕残留。

与「加载字幕」（editing/subtitle.entries_to_segments，把 ASS 映射为
切片标记的编辑用途）互不替代、互不干扰：本模块只做全屏叠加显示，
不触碰切片/时间轴数据。
"""

from __future__ import annotations

import bisect
import itertools
import logging
from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
)
from PyQt6.QtWidgets import QWidget

from .editing.subtitle import SubtitleEntry, parse_ass

logger = logging.getLogger("renpy_overlay.video.clip.subtitle_overlay")

#: 底部安全边距（窗口像素）：字幕底边到窗口/画布底边
MARGIN_BOTTOM_PX = 24
#: 控制条让位高度（窗口像素）：56 控制条 + 24 底距 + 12 间隙
#: （与 fullscreen_player.CONTROL_BAR_HEIGHT 同口径；本地常量避免循环导入）
BAR_CLEARANCE_PX = 92
#: 字幕主字号 = 视频高度比例（与 ASS_HEADER 1080p 下 64px ≈ 5.9% 同量级）
FONT_HEIGHT_RATIO = 0.05
#: 文本最大宽度占视频/画布宽度比例（超宽自动换行）
MAX_WIDTH_RATIO = 0.9
#: 行距（字号倍数）
LINE_SPACING = 1.3
#: 内边距/描边随字号的比例（与 ASS_HEADER Outline=2/FontSize=64 同量级）
PADDING_RATIO = 0.35
OUTLINE_RATIO = 1 / 14
#: 字号下限（窗口像素）：极小窗口/视频时保可读
MIN_FONT_PX = 16
#: 字体（与 ASS_HEADER Style 的 Microsoft YaHei 一致，中文渲染兜底）
SUBTITLE_FONT_FAMILY = "Microsoft YaHei"
#: 半透明底不透明度（0-255）
BG_ALPHA = 150

#: 快照版本号（进程内单调递增）：防新旧控制器的快照 version 撞号，
#: 渲染器以 version 判断是否重传纹理，撞号会漏传新字幕
_SNAPSHOT_VERSIONS = itertools.count(1)


# ---------------------------------------------------------------- 纯函数与数据结构


@dataclass(frozen=True)
class SubtitleLayout:
    """字幕几何布局输入：视频逻辑尺寸 + 窗口像素尺寸 + 控制条状态。"""

    video_w: int
    video_h: int
    window_w: int
    window_h: int
    bar_visible: bool


@dataclass(frozen=True)
class RasterizedSubtitle:
    """光栅化产物：RGBA8888 像素 + 视频逻辑空间 dst 矩形。"""

    pixels: bytes
    width: int  # 像素尺寸（dst 尺寸 × scale，按窗口分辨率光栅化保清晰）
    height: int
    dst_x: int  # 逻辑坐标（SDL_RenderSetLogicalSize 的 RenderCopy 坐标系）
    dst_y: int
    dst_w: int
    dst_h: int


@dataclass(frozen=True)
class SubtitleSnapshot:
    """渲染线程消费的不可变快照（pixels=None 表示本帧无字幕）。"""

    version: int
    pixels: bytes | None
    width: int
    height: int
    dst_x: int
    dst_y: int
    dst_w: int
    dst_h: int


def find_same_name_ass(video_path: str) -> Path | None:
    """视频路径 → 同目录同名 ``.ass`` 路径（存在才返回；否则 None）。"""
    path = Path(video_path).with_suffix(".ass")
    return path if path.is_file() else None


def load_fullscreen_subtitle(video_path: str) -> list[SubtitleEntry]:
    """进入全屏时的同名 ASS 自动加载（不存在/失败/空条目静默降级）。

    每次进入全屏都按当前视频重新查找调用（本函数每次全新读取）；
    任何失败仅经 logger 输出一条提示并返回空列表，不抛异常——
    全屏播放照常可用。
    """
    ass_path = find_same_name_ass(video_path)
    if ass_path is None:
        logger.info("全屏字幕：未找到同名 ASS，跳过加载（%s）", Path(video_path).name)
        return []
    try:
        text = ass_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        logger.warning("全屏字幕：ASS 读取失败（%s）", ass_path, exc_info=True)
        return []
    entries = parse_ass(text)
    if not entries:
        logger.info("全屏字幕：ASS 无有效字幕条目（%s）", ass_path.name)
        return []
    entries.sort(key=lambda e: e.start_ms)
    logger.info("全屏字幕：已加载 %d 条（%s）", len(entries), ass_path.name)
    return entries


def entry_at(
    entries: list[SubtitleEntry], ms: int, starts: list[int] | None = None
) -> SubtitleEntry | None:
    """按播放毫秒命中当前条目（``start <= ms < end``；间隙返回 None）。

    条目须按 start_ms 升序（load_fullscreen_subtitle 保证）；``starts``
    为预计算的 start_ms 列表（控制器逐帧调用时传入，免重复构建）。
    重叠条目取开始最晚的覆盖者（向前回溯扫描，常规字幕量级代价可忽略）。
    """
    if not entries:
        return None
    if starts is None:
        starts = [e.start_ms for e in entries]
    idx = bisect.bisect_right(starts, int(ms)) - 1
    while idx >= 0:
        e = entries[idx]
        if e.start_ms <= ms < e.end_ms:
            return e
        idx -= 1
    return None


# ---------------------------------------------------------------- 光栅化（SDL 路径）


def _fit_scale(layout: SubtitleLayout) -> float:
    """SDL logical-size 等比适配比例（min 宽高比；非法输入回退 1.0）。"""
    if layout.video_w <= 0 or layout.video_h <= 0 or layout.window_w <= 0 or layout.window_h <= 0:
        return 1.0
    return min(layout.window_w / layout.video_w, layout.window_h / layout.video_h)


def _wrap_by_width(metrics: QFontMetrics, line: str, max_w: int) -> list[str]:
    """超宽行按字宽贪心硬换行（CJK 友好；主要换行已由 ASS ``\\N`` 承担）。"""
    lines: list[str] = []
    cur = ""
    cur_w = 0.0
    for ch in line:
        w = metrics.horizontalAdvance(ch)
        if cur and cur_w + w > max_w:
            lines.append(cur)
            cur, cur_w = ch, w
        else:
            cur += ch
            cur_w += w
    if cur:
        lines.append(cur)
    return lines or [""]


def _subtitle_lines(metrics: QFontMetrics, text: str, max_w: int) -> list[str]:
    """字幕文本 → 渲染行列表（``\\n`` 分行 + 超宽行自动换行）。"""
    lines: list[str] = []
    for raw in text.split("\n"):
        lines.extend(_wrap_by_width(metrics, raw, max_w))
    return lines


def _paint_subtitle_block(painter: QPainter, font: QFont, lines: list[str], w: int, h: int) -> None:
    """半透明圆角底 + 黑描边白字（SDL 光栅化与 Qt 标签共用样式）。

    与 ASS_HEADER 的 Outline 风格一致（黑描边白字）；描边经
    QPainterPath stroke（两倍笔宽）+ fill 实现——fill 覆盖描边内半，
    留下外半作边框。
    """
    pixel = font.pixelSize()
    pad = max(4, round(pixel * PADDING_RATIO))
    outline = max(2, round(pixel * OUTLINE_RATIO))
    radius = max(4, pad // 2)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(0, 0, 0, BG_ALPHA))
    painter.drawRoundedRect(QRectF(0, 0, w, h), radius, radius)
    painter.setFont(font)
    metrics = QFontMetrics(font)
    pen = QPen(QColor(0, 0, 0), outline * 2)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    path = QPainterPath()
    baseline0 = outline + pad + metrics.ascent()
    step = round(pixel * LINE_SPACING)
    for i, ln in enumerate(lines):
        x = (w - metrics.horizontalAdvance(ln)) / 2.0
        path.addText(QPointF(x, baseline0 + i * step), font, ln)
    painter.strokePath(path, pen)
    painter.fillPath(path, QColor(255, 255, 255))


def rasterize_subtitle(text: str, layout: SubtitleLayout) -> RasterizedSubtitle:
    """字幕文本 → RGBA8888 像素 + 逻辑空间 dst 矩形（Qt 主线程绘制）。

    像素按窗口 scale 光栅化（全屏窗口原生分辨率下文字清晰），dst 矩形
    换算回视频逻辑空间。格式约定：QImage ``Format_RGBA8888`` 的内存
    字节序（R,G,B,A）对应 ``SDL_PIXELFORMAT_ABGR8888``，渲染线程可
    直传；绘制失败抛异常由控制器捕获降级（不影响播放）。
    """
    scale = _fit_scale(layout)
    font_px = max(MIN_FONT_PX, round(layout.video_h * FONT_HEIGHT_RATIO * scale))
    max_w_px = max(64, round(layout.video_w * MAX_WIDTH_RATIO * scale))
    font = QFont(SUBTITLE_FONT_FAMILY)
    font.setPixelSize(font_px)
    metrics = QFontMetrics(font)
    lines = _subtitle_lines(metrics, text, max_w_px)
    padding = max(4, round(font_px * PADDING_RATIO))
    outline = max(2, round(font_px * OUTLINE_RATIO))
    text_w = max(metrics.horizontalAdvance(ln) for ln in lines)
    text_h = round(font_px * LINE_SPACING) * len(lines)
    w = text_w + padding * 2 + outline * 2
    h = text_h + padding * 2 + outline * 2

    img = QImage(w, h, QImage.Format.Format_RGBA8888)
    img.fill(0)  # 全透明底：圆角外的四角不遮挡画面
    painter = QPainter(img)
    try:
        _paint_subtitle_block(painter, font, lines, w, h)
    finally:
        painter.end()

    stride = img.bytesPerLine()
    row_bytes = w * 4
    # PyQt6 的 constBits() 返回无大小的 sip.voidptr：setsize 后才能转 bytes
    ptr = img.constBits()
    ptr.setsize(img.sizeInBytes())
    buf = bytes(ptr)
    if stride == row_bytes:
        pixels = buf
    else:  # 行有对齐填充时逐行抽取（QImage 可能按行补齐字节数）
        pixels = b"".join(buf[y * stride : y * stride + row_bytes] for y in range(h))

    dst_w = max(1, round(w / scale))
    dst_h = max(1, round(h / scale))
    margin = round(MARGIN_BOTTOM_PX / scale)
    clearance = round(BAR_CLEARANCE_PX / scale) if layout.bar_visible else 0
    dst_x = (layout.video_w - dst_w) // 2
    dst_y = max(0, layout.video_h - margin - clearance - dst_h)
    return RasterizedSubtitle(pixels, w, h, dst_x, dst_y, dst_w, dst_h)


# ---------------------------------------------------------------- 控制器


def _hidden_snapshot() -> SubtitleSnapshot:
    """无字幕/几何未就绪的隐藏快照（渲染器跳过绘制即隐藏）。"""
    return SubtitleSnapshot(next(_SNAPSHOT_VERSIONS), None, 0, 0, 0, 0, 0, 0)


class FullscreenSubtitleController:
    """全屏字幕控制器：命中条目 → 双路径渲染分发（主线程对象）。

    attach 路径绑定 :class:`SubtitleLabel` 后文本直推（不走快照）；
    SDL 路径每次文本/几何变化重光栅化并发布不可变快照（渲染线程经
    provider 读取），发布后经 ``on_change`` 回调通知宿主触发渲染器
    重绘——暂停态的控制条让位/退出清理也能及时上屏。
    """

    def __init__(
        self,
        entries: list[SubtitleEntry],
        *,
        video_w: int = 0,
        video_h: int = 0,
        on_change=None,
        rasterizer=None,
    ) -> None:
        self._entries = sorted(entries, key=lambda e: e.start_ms)
        self._starts = [e.start_ms for e in self._entries]
        self._video_w = int(video_w)
        self._video_h = int(video_h)
        self._window_w = 0
        self._window_h = 0
        self._bar_visible = False
        self._text: str | None = None
        self._snapshot: SubtitleSnapshot | None = None
        self._label: QWidget | None = None
        self._on_change = on_change
        self._rasterizer = rasterizer or rasterize_subtitle

    # ---- 查询 ---------------------------------------------------------------

    def snapshot(self) -> SubtitleSnapshot | None:
        """最新快照（渲染线程调用；frozen dataclass 属性读跨线程安全）。"""
        return self._snapshot

    # ---- 输入（全部主线程调用） -----------------------------------------------

    def configure_window(self, width: int, height: int) -> None:
        """注入窗口像素尺寸（SDL 路径 rebind 完成回调；变化即重发布）。"""
        if (int(width), int(height)) == (self._window_w, self._window_h):
            return
        self._window_w = int(width)
        self._window_h = int(height)
        self._republish()

    def set_bar_visible(self, visible: bool) -> None:
        """控制条显隐同步：字幕让位/回落（attach 路径直推标签）。"""
        if visible == self._bar_visible:
            return
        self._bar_visible = bool(visible)
        if self._label is not None:
            self._label.set_bar_visible(self._bar_visible)
            return
        self._republish()

    def update_position(self, ms: int) -> None:
        """播放位置推进（每上屏一帧触发；命中条目变化才重发布）。"""
        entry = entry_at(self._entries, int(ms), starts=self._starts)
        text = entry.render() if entry is not None else None
        if text == self._text:
            return
        self._text = text
        if self._label is not None:
            self._label.set_subtitle_text(text)
            return
        self._republish()

    def bind_label(self, label: QWidget) -> None:
        """attach 路径：绑定 Qt 标签（此后文本直推，不再发布快照）。"""
        self._label = label

    def reset(self) -> None:
        """退出全屏清理：解绑标签、清文本与快照（嵌入播放无残留）。"""
        label, self._label = self._label, None
        if label is not None:
            label.set_subtitle_text(None)
        self._text = None
        self._snapshot = None
        if self._on_change is not None:
            self._on_change()

    # ---- 发布 ----------------------------------------------------------------

    def _republish(self) -> None:
        """按当前文本与几何重发布（SDL 路径；label 模式文本已直推）。"""
        if self._text is None:
            self._snapshot = _hidden_snapshot()
            self._notify_change()
            return
        if self._video_w <= 0 or self._video_h <= 0 or self._window_w <= 0 or self._window_h <= 0:
            # 几何未就绪（SDL 路径 rebind 完成前）：先不显示，避免乱帧
            self._snapshot = _hidden_snapshot()
            self._notify_change()
            return
        layout = SubtitleLayout(
            self._video_w,
            self._video_h,
            self._window_w,
            self._window_h,
            self._bar_visible,
        )
        try:
            raster = self._rasterizer(self._text, layout)
            self._snapshot = SubtitleSnapshot(
                next(_SNAPSHOT_VERSIONS),
                raster.pixels,
                raster.width,
                raster.height,
                raster.dst_x,
                raster.dst_y,
                raster.dst_w,
                raster.dst_h,
            )
        except Exception:
            # 绘制失败降级为不显示字幕（不影响播放与音频时钟）；重发布
            # 仅发生在条目/几何变化时，告警不会刷屏
            logger.warning("全屏字幕光栅化失败，本帧隐藏", exc_info=True)
            self._snapshot = _hidden_snapshot()
        self._notify_change()

    def _notify_change(self) -> None:
        if self._on_change is not None:
            self._on_change()


# ---------------------------------------------------------------- attach 路径标签


class SubtitleLabel(QWidget):
    """attach 全屏路径的字幕标签：画布上的原生子控件，Qt 自绘。

    原生属性（WA_NativeWindow）与 SDL 画布（同为原生子 HWND）构成
    兄弟窗口层序——非原生兄弟会被原生画布遮挡（Qt 窗口系统约束），
    show 后 raise_ 维持字幕在画面之上；WA_TransparentForMouseEvents
    保证鼠标活动（唤醒控制条）穿透到画布→全屏窗口链路。
    """

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._text: str | None = None
        self._lines: list[str] = []
        self._bar_visible = False
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setAutoFillBackground(False)
        self.hide()

    # ---- 输入 ----------------------------------------------------------------

    def set_subtitle_text(self, text: str | None) -> None:
        """当前字幕文本（None 隐藏）；两行文本按 ``\\n`` 分行绘制。"""
        self._text = text
        if text is None:
            self.hide()
            return
        self._apply_font()
        self.reposition()
        self.show()
        self.raise_()

    def set_bar_visible(self, visible: bool) -> None:
        """控制条显隐 → 让位/回落（几何重排）。"""
        self._bar_visible = bool(visible)
        if self._text is not None:
            self.reposition()
            self.update()

    def reposition(self) -> None:
        """画布底部居中重排（文本变化/窗口 resize/让位切换共用出口）。"""
        parent = self.parentWidget()
        if parent is None or self._text is None:
            return
        metrics = QFontMetrics(self.font())
        max_w = max(120, round(parent.width() * MAX_WIDTH_RATIO))
        self._lines = _subtitle_lines(metrics, self._text, max_w)
        pixel = self.font().pixelSize()
        pad = max(4, round(pixel * PADDING_RATIO))
        outline = max(2, round(pixel * OUTLINE_RATIO))
        text_w = max(metrics.horizontalAdvance(ln) for ln in self._lines)
        text_h = round(pixel * LINE_SPACING) * len(self._lines)
        w = text_w + pad * 2 + outline * 2
        h = text_h + pad * 2 + outline * 2
        w = min(w, parent.width())
        margin = MARGIN_BOTTOM_PX + (BAR_CLEARANCE_PX if self._bar_visible else 0)
        x = max(0, (parent.width() - w) // 2)
        y = max(0, parent.height() - margin - h)
        self.setGeometry(x, y, w, h)

    def _apply_font(self) -> None:
        """字号随画布高度缩放（比例口径与 SDL 光栅化一致，略缩防溢出）。"""
        font = QFont(SUBTITLE_FONT_FAMILY)
        parent = self.parentWidget()
        base = parent.height() if parent is not None else 720
        font.setPixelSize(max(MIN_FONT_PX, round(base * FONT_HEIGHT_RATIO * 0.9)))
        self.setFont(font)

    def paintEvent(self, event) -> None:  # noqa: N802 - 自绘字幕（背景+描边文本）
        if not self._text:
            return
        painter = QPainter(self)
        try:
            _paint_subtitle_block(painter, self.font(), self._lines, self.width(), self.height())
        finally:
            painter.end()
