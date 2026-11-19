"""快捷菜单锚点窗口：独立圆形半透明悬浮钮，承载快捷菜单的开关入口。

需求（.raw_plans/future_右键快捷菜单_分离）：流式输出窗口与截图区域同时
居中时，右键快捷菜单容易误入截图区域干扰识别，故把快捷菜单从流式双窗上
拆出 —— 标题/正文窗不再响应右键，改由本锚点承载：锁定态左键单击松开即
打开/关闭快捷菜单，双击在锁定/解锁两态间切换，解锁态可左键按住拖动位置
（单击不动作）。锚点启动初始为解锁态（可直接拖到顺手的位置摆放，单击不
动作）；双击切为锁定态后即以单击开合菜单。

视觉与交互惯例：

- 窗口标志与遥控截图小圆窗（``remote_screenshot_window``）一致：无边框、
  置顶、Tool、透明背景、不抢焦点（``WA_ShowWithoutActivating``）；仅 Qt
  主线程使用，显示一律走 Qt ``show()``；
- 全窗口矩形垫一层 alpha≥1 的极低透明底：Windows 对 layered window
  （``WA_TranslucentBackground``）的命中测试是逐像素的，alpha=0 的像素
  直接把鼠标落到下层窗口（mouse_lock_window 同款实测结论）——垫层保证
  圆形四角不存在完全透明区域，点击不会穿透到下层游戏窗口；
- 图标经 QSvgRenderer 矢量渲染 ``assets/icons/设置_setting.svg``（保留
  素材原 #333 描边，即「保持现有颜色风格」），窗口尺寸变化时按比例重渲染；
  QtSvg 缺失/加载失败降级为纯圆形底（不影响交互）；
- 单击判定：press 与 release 位移均在容差内即单击；**仅锁定态**单击在松开
  时立即触发菜单开合（不做双击延迟等待 —— 取舍：优先单击即时性，双击的
  第二击会被模态菜单作为“菜单外点击”吞掉并关闭刚打开的菜单，开合闪烁为
  已接受代价）。第二击的判定改由 :class:`AnchorContextMenu` 记录菜单外
  左键按下的位置与时刻，宿主按“系统双击时间 + 位移容差”精确识别，见
  ``host_core._open_menu_from_anchor``；本窗口的 DClick 处理器作为菜单未
  打开等边缘时序的兜底。解锁态单击不动作（仅拖动与双击回锁），与流式/
  截图窗“未锁定单击无动作”的惯例一致。
- 解锁态拖动带死区：按下后位移超过容差才真正移动，避免单击手抖挪动锚点；
  双击后 0.5s 内的单击被抑制（``CLICK_SUPPRESS_SECONDS``）。
- 锁定态自动隐藏（离开满 3 秒隐藏、进入立即显示）：仅锁定态生效，解锁态
  （可拖动）恒显示；判定与计时抽为 :class:`AnchorAutoHidePolicy` 纯状态机
  （时钟/光标位置全部由调用方注入，离线测试无需真实窗口与真实 3 秒等待），
  窗口层经周期 QTimer 轮询全局光标位置执行显隐 —— 隐藏后窗口不再收鼠标
  事件，进入检测只能靠轮询；右键快捷菜单打开期间宿主经
  ``suspend_auto_hide`` 暂停（模态 grab 下锚点收不到 leave/enter，且鼠标
  常停在菜单上＝锚点外），菜单关闭时 ``resume_auto_hide`` 按当前位置重算。

菜单弹出位置的侧向自适应（贴边、不覆盖锚点）见 :func:`menu_popup_position`。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from pathlib import Path

from PyQt6.QtCore import QPoint, QRect, QSize, Qt, QTimer
from PyQt6.QtGui import QColor, QCursor, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QMenu, QWidget

try:
    from PyQt6.QtSvg import QSvgRenderer

    _HAS_QTSVG = True
except ImportError:  # 打包缺 QtSvg DLL 等极端场景：锚点降级为纯圆形底
    QSvgRenderer = None
    _HAS_QTSVG = False

logger = logging.getLogger("renpy_overlay.quick_menu_anchor")

#: 锚点圆形底色（主题淡蓝 #ADD8E6，与标题/正文文字同一视觉语言），半透明
ANCHOR_FILL_COLOR = QColor(173, 216, 230, 110)
#: 全窗垫底层 alpha：必须大于 0（alpha=0 像素命中穿透，见模块 docstring），
#: 取最小值 1 保证四角无视觉干扰
CORNER_UNDERLAY_ALPHA = 1
#: 解锁态虚线描边（提示可拖动；锁定态无描边）
UNLOCKED_BORDER_COLOR = QColor(70, 90, 110, 170)
UNLOCKED_BORDER_WIDTH = 2
#: 图标边长 = 直径的比例（需求：不超出窗口的前提下尽量覆盖满）
ICON_RELATIVE_SIZE = 0.8
#: 判定"点击"的最大位移（像素）：超过视为拖动（与流式窗/遥控窗同容差）
CLICK_MOVE_TOLERANCE = 4
#: 双击后的单击抑制窗（秒）：吞掉双击余波/三击（与流式窗同名常量同值）
CLICK_SUPPRESS_SECONDS = 0.5
#: 锁定态光标持续离开多少秒后自动隐藏锚点（需求：满 3 秒才隐藏，非离开瞬间）
AUTO_HIDE_AFTER_SECONDS = 3.0
#: 自动隐藏判定轮询周期（毫秒）：隐藏后窗口收不到鼠标事件，进入唤醒全靠轮询
AUTO_HIDE_POLL_INTERVAL_MS = 100
#: 自动隐藏状态机动作：恢复显示 / 隐藏（窗口层据此执行 show()/hide()）
ACTION_SHOW = "show"
ACTION_HIDE = "hide"
#: 图标资产（素材描边 #333 原样保留；路径基准同 stream/icons.py）
ANCHOR_ICON_PATH = Path(__file__).parent / "assets" / "icons" / "设置_setting.svg"


def icon_size_for(diameter: int) -> int:
    """直径 → 图标边长（纯函数，离线测试用）：直径 × 0.8，下限 1。"""
    return max(1, int(diameter * ICON_RELATIVE_SIZE))


def is_anchor_reclick(
    dismiss_global: QPoint | None,
    dismiss_monotonic: float | None,
    press_global: QPoint | None,
    press_monotonic: float | None,
    double_click_ms: int,
    tolerance: int = CLICK_MOVE_TOLERANCE,
) -> bool:
    """菜单外第二击是否构成锚点双击（纯函数，离线测试用）。

    判据与 Qt/系统原生双击一致：

    - 时间：第二次按下距第一次按下（不是松开）不超过 ``double_click_ms``；
    - 位置：第二次按下距第一次按下的切比雪夫位移不超过 ``tolerance``；
    - 任一输入缺失或时间倒序（时钟异常）一律 False。

    ``dismiss_global`` / ``dismiss_monotonic`` 来自 :class:`AnchorContextMenu`
    记录的菜单外左键按下；``press_global`` / ``press_monotonic`` 来自锚点
    记录的上一次单击按下。
    """
    if (
        dismiss_global is None
        or dismiss_monotonic is None
        or press_global is None
        or press_monotonic is None
    ):
        return False
    elapsed = dismiss_monotonic - press_monotonic
    if elapsed < 0.0 or elapsed * 1000.0 > double_click_ms:
        return False
    return (
        abs(dismiss_global.x() - press_global.x()) <= tolerance
        and abs(dismiss_global.y() - press_global.y()) <= tolerance
    )


def default_anchor_position(screen: QRect, diameter: int) -> QPoint:
    """首次运行（无 layout 记录）的锚点默认位置（纯函数）：屏幕可用区域中心。"""
    return QPoint(
        screen.center().x() - diameter // 2,
        screen.center().y() - diameter // 2,
    )


def menu_popup_position(anchor: QRect, menu_size: QSize, screen: QRect) -> QPoint:
    """快捷菜单弹出位置（纯函数，离线测试用）：按锚点与屏幕边缘的距离选边。

    规则（需求：自适应出现在锚点哪一侧、紧贴锚点边缘、不可覆盖锚点）：

    - 右侧放得下 → 紧贴锚点右缘（间隙 1px）；否则左侧放得下 → 紧贴左缘；
    - 两侧均放不下（菜单过宽）：取剩余空间大的一侧并钳入屏幕内 —— 该极端
      情况下完整可见优先于不覆盖（放哪都会与锚点水平重叠）；
    - 垂直：菜单顶与锚点顶对齐，底边超出屏幕时上移、越顶时钳到屏幕顶。

    坐标全部为 Qt 全局逻辑坐标（与锚点 ``geometry()`` 同口径）。放得下的
    分支在构造上保证菜单矩形与锚点矩形不相交。
    """
    gap = 1
    width = max(1, menu_size.width())
    height = max(1, menu_size.height())
    right_space = screen.right() - anchor.right()
    left_space = anchor.left() - screen.left()
    if right_space >= width + gap:
        x = anchor.right() + gap
    elif left_space >= width + gap:
        x = anchor.left() - gap - width
    elif right_space >= left_space:
        x = min(anchor.right() + gap, screen.right() - width + 1)
    else:
        x = max(anchor.left() - gap - width, screen.left())
    y = anchor.top()
    if y + height > screen.bottom() + 1:
        y = screen.bottom() + 1 - height
    if y < screen.top():
        y = screen.top()
    return QPoint(x, y)


class AnchorAutoHidePolicy:
    """锁定态锚点自动隐藏判定（纯状态机；时钟与光标位置由调用方注入）。

    只回答「此刻应显示还是隐藏」：``poll`` / ``set_locked`` / ``suspend`` /
    ``resume`` 均返回 :data:`ACTION_SHOW` / :data:`ACTION_HIDE` / ``None``
    动作由窗口层执行，本类不触碰任何 Qt 对象；全部输入（光标是否在窗口内、
    当前 monotonic 时刻）由调用方给出，离线测试无需真实 QWidget 与真实
    3 秒等待。

    规则（需求）：

    - 仅锁定态计时：解锁态恒显示、清计时（锁定切换时重置，不遗留旧计时）；
    - 离开满 ``hide_after_seconds`` 秒才隐藏；期间进入立即取消（不闪烁、
      不先隐藏再显示）；反复离开/进入以最近一次离开为计时起点 —— 计时
      单值 ``_leave_since``，天然保证同一时刻至多一个待触发隐藏计时；
    - 隐藏后光标进入立即 ``ACTION_SHOW``；
    - ``suspend``（右键快捷菜单打开）取消计时并强制显示，``resume`` 按
      当前位置重算起点，菜单打开期间鼠标停在菜单上不会触发误隐藏。
    """

    def __init__(
        self,
        hide_after_seconds: float = AUTO_HIDE_AFTER_SECONDS,
        locked: bool = True,
    ) -> None:
        self._hide_after = max(0.0, float(hide_after_seconds))
        self._locked = bool(locked)
        self._visible = True
        self._leave_since: float | None = None
        self._suspended = False

    @property
    def visible(self) -> bool:
        """状态机当前的期望可见性（与窗口实际显隐解耦，窗口层负责执行）。"""
        return self._visible

    @property
    def suspended(self) -> bool:
        """是否处于暂停期（右键快捷菜单打开等模态场景）。"""
        return self._suspended

    def reset(self, locked: bool | None = None) -> None:
        """全量重置（apply_layout 等外部入口）：恢复显示、清计时、解除暂停。

        ``locked`` 给出时同步状态机锁定态：layout 恢复的锁定态必须写回状态
        机，否则自动隐藏仍按构造期的旧默认值计时（锁定态不隐藏 / 解锁态
        误隐藏）；``None`` 表示沿用当前锁定态。
        """
        if locked is not None:
            self._locked = bool(locked)
        self._visible = True
        self._leave_since = None
        self._suspended = False

    def set_locked(self, locked: bool, inside: bool, now: float) -> str | None:
        """锁定态切换（需求：切换时重置计时与显示状态，不遗留旧计时）。

        解锁：恒显示并清计时；锁定：按当前光标位置重算起点（在窗外则从
        切换时刻起算，满 ``hide_after_seconds`` 才隐藏）。
        """
        self._locked = bool(locked)
        if not self._locked:
            self._leave_since = None
            return self._show_once()
        if self._suspended:
            return None  # 暂停期不启动计时（resume 时统一重算）
        return self._poll_locked(inside, now)

    def suspend(self) -> str | None:
        """暂停（宿主：快捷菜单打开）：取消计时并强制显示。"""
        self._suspended = True
        self._leave_since = None
        return self._show_once()

    def resume(self, inside: bool, now: float) -> str | None:
        """解除暂停（宿主：菜单关闭）：按当前光标位置重算计时起点。"""
        self._suspended = False
        if not self._locked:
            self._leave_since = None
            return self._show_once()
        return self._poll_locked(inside, now)

    def poll(self, inside: bool, now: float) -> str | None:
        """周期轮询 / enter-leave 事件共用的判定入口。"""
        if not self._locked or self._suspended:
            self._leave_since = None
            return self._show_once()
        return self._poll_locked(inside, now)

    def _poll_locked(self, inside: bool, now: float) -> str | None:
        """锁定态且未暂停的判定：进入取消计时并显示；离开满限时隐藏。"""
        if inside:
            self._leave_since = None
            return self._show_once()
        if not self._visible:
            return None  # 已隐藏且光标仍在外：等待进入唤醒
        if self._leave_since is None:
            self._leave_since = float(now)  # 首次发现离开：从现在起算
            return None
        if float(now) - self._leave_since >= self._hide_after:
            self._visible = False
            self._leave_since = None
            return ACTION_HIDE
        return None

    def _show_once(self) -> str | None:
        """已在显示则不动（避免闪烁），隐藏中才给出 ACTION_SHOW。"""
        if self._visible:
            return None
        self._visible = True
        return ACTION_SHOW


class AnchorContextMenu(QMenu):
    """快捷菜单：记录“菜单外左键按下”的位置与时刻（锚点双击判定用）。

    QMenu 以模态 exec 弹出并持续持有鼠标 grab，双击的第二击不会回到锚点；
    本类在鼠标按下处理器里先记录菜单外的左键按下（逻辑全局坐标 + monotonic
    时刻），再由宿主用 :func:`is_anchor_reclick` 按“系统双击时间 + 位移容差”
    判定。Esc 关闭不经过鼠标事件，因此不会被误判为第二击；菜单内按下
    （选中项）同样不记录。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.dismiss_global: QPoint | None = None
        self.dismiss_monotonic: float | None = None

    def _record_outside_press(
        self,
        button: Qt.MouseButton,
        local_pos: QPoint,
        global_pos: QPoint,
        now: float | None = None,
    ) -> bool:
        """记录首次“菜单外左键按下”（纯状态更新，离线测试可直接调用）。"""
        if self.dismiss_global is not None:
            return False
        if button != Qt.MouseButton.LeftButton:
            return False
        if self.rect().contains(local_pos):
            return False
        self.dismiss_global = QPoint(global_pos)
        self.dismiss_monotonic = time.monotonic() if now is None else float(now)
        return True

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self._record_outside_press(
            event.button(), event.position().toPoint(), event.globalPosition().toPoint()
        )
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        # QMenu 未重写 DClick：默认实现会转调 mousePressEvent；显式记录一次，
        # _record_outside_press 的“仅首次”守卫保证不重复
        self._record_outside_press(
            event.button(), event.position().toPoint(), event.globalPosition().toPoint()
        )
        super().mouseDoubleClickEvent(event)


class QuickMenuAnchorWindow(QWidget):
    """快捷菜单锚点：圆形半透明悬浮钮 + 双击锁定/解锁 + 拖动/单击开合菜单。

    默认解锁态（可左键按住拖动摆放，单击不动作）；双击切换为锁定态后单击
    才开合快捷菜单。``apply_layout`` 为 layout 启动恢复入口（直径/位置/锁定态
    一次应用；layout 记录中的锁定态优先于本默认）。窗口不含业务逻辑，开合
    菜单经 ``on_toggle_menu`` 回调交宿主处理（菜单构建在 QuickMenu，定位经
    ``menu_popup_position``）。
    """

    def __init__(
        self,
        diameter: int,
        on_toggle_menu=None,
        initial_pos: tuple[int, int] | None = None,
        auto_hide_after: float = AUTO_HIDE_AFTER_SECONDS,
        cursor_pos: Callable[[], QPoint] | None = None,
        timer_factory: Callable[[int, Callable[[], None]], QTimer] | None = None,
    ) -> None:
        super().__init__(None)
        # 标志必须在 show 之前一次固定（与遥控截图小圆窗同惯例）
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle("renpy-overlay · quick menu anchor")
        self._on_toggle_menu = on_toggle_menu
        # 默认解锁态：可左键按住拖动摆放，单击不动作；双击切为锁定态后单击
        # 才开合快捷菜单（layout 记录存在时由 apply_layout 覆盖为上次状态）
        self._locked = False
        self._diameter = max(1, int(diameter))
        self.setFixedSize(self._diameter, self._diameter)
        self._icon_pixmap: QPixmap | None = None
        self._render_icon()
        if initial_pos is not None:
            self.move(QPoint(int(initial_pos[0]), int(initial_pos[1])))
        self._press_global: QPoint | None = None
        self._press_monotonic: float | None = None
        self._dragging = False
        self._drag_grab = QPoint()
        # 双击后的单击抑制截止时刻（monotonic 秒）：吞掉双击余波/三击
        self._suppress_click_until = 0.0
        # 最近一次“被认定为单击”的按下位置/时刻：宿主判定菜单外第二击用
        self._last_click_press_global: QPoint | None = None
        self._last_click_press_monotonic: float | None = None
        # ---- 锁定态自动隐藏（判定见 AnchorAutoHidePolicy，窗口层只执行动作）----
        # 状态机初始锁定态必须与窗口初始态同源：解锁态恒显示、不计时，启动
        # 后不会因自动隐藏逻辑而闪烁或误隐藏
        self._auto_hide = AnchorAutoHidePolicy(auto_hide_after, locked=self._locked)
        # 光标读数可注入（offscreen 测试无真实光标；默认读 Qt 全局逻辑坐标）
        self._cursor_pos = cursor_pos or (lambda: QCursor.pos())
        # QTimer 挂在窗口下：窗口销毁时定时器随之销毁（closeEvent 另行停止双保险）
        self._auto_hide_timer = (timer_factory or self._make_auto_hide_timer)(
            AUTO_HIDE_POLL_INTERVAL_MS, self._auto_hide_tick
        )
        self._auto_hide_polling = False

    # ---- 对外接口 -----------------------------------------------------------

    @property
    def locked(self) -> bool:
        return self._locked

    @property
    def diameter(self) -> int:
        return self._diameter

    @property
    def last_click_press_global(self) -> QPoint | None:
        """最近一次被认定为单击的按下全局坐标（菜单外第二击判定用）。"""
        if self._last_click_press_global is None:
            return None
        return QPoint(self._last_click_press_global)

    @property
    def last_click_press_monotonic(self) -> float | None:
        """最近一次被认定为单击的按下 monotonic 时刻（双击间隔起算点）。"""
        return self._last_click_press_monotonic

    def suppress_clicks(self, seconds: float) -> None:
        """在接下来 ``seconds`` 秒内忽略单击（宿主兜底判定切锁后调用）。"""
        self._suppress_click_until = max(
            self._suppress_click_until, time.monotonic() + max(0.0, float(seconds))
        )

    def suspend_auto_hide(self) -> None:
        """暂停自动隐藏（宿主：右键快捷菜单打开）：取消计时并保持显示。

        模态菜单持有鼠标 grab，锚点收不到 leave/enter，且鼠标常停在菜单
        上（＝锚点外）；不暂停会把“用户在菜单上停留”误判为持续离开。
        """
        self._apply_auto_hide_action(self._auto_hide.suspend())

    def resume_auto_hide(self) -> None:
        """恢复自动隐藏（宿主：菜单关闭）：按当前光标位置重算计时起点。"""
        self._apply_auto_hide_action(
            self._auto_hide.resume(self._cursor_inside(), time.monotonic())
        )

    def apply_layout(
        self,
        diameter: int,
        pos: tuple[int, int] | None = None,
        locked: bool = False,
    ) -> None:
        """layout 启动恢复入口：直径/位置/锁定态一次应用（直径恢复优先于 config）。

        ``locked`` 缺省为新初始解锁态；layout 记录中的锁定态由宿主显式传入
        并优先覆盖本默认（保留用户上次状态）。
        """
        self._locked = bool(locked)
        self._diameter = max(1, int(diameter))
        self.setFixedSize(self._diameter, self._diameter)
        if pos is not None:
            self.move(QPoint(int(pos[0]), int(pos[1])))
        # 布局恢复是启动入口：清掉可能残留的按压/拖动/抑制状态
        self._dragging = False
        self._press_global = None
        self._press_monotonic = None
        self._suppress_click_until = 0.0
        self._last_click_press_global = None
        self._last_click_press_monotonic = None
        # 自动隐藏状态全量重置并同步锁定态（需求：外部入口停止/重算计时，
        # 不遗留误隐藏；layout 恢复的 locked 必须写入状态机，否则后续自动
        # 隐藏仍按构造期初值判定）
        self._auto_hide.reset(locked=self._locked)
        # setFixedSize 尺寸不变时不触发 resizeEvent，显式重渲染保证图标随直径
        self._render_icon()
        self.update()

    def toggle_lock(self) -> None:
        """切换锁定态并重绘（DClick 兜底与宿主菜单外第二击判定共用）。"""
        self._locked = not self._locked
        # 第二击判定已消费本次单击记录，清掉避免下次误用
        self._last_click_press_global = None
        self._last_click_press_monotonic = None
        # 锁定切换重置自动隐藏状态（解锁恒显示；锁定按当前位置重算起点）
        self._apply_auto_hide_action(
            self._auto_hide.set_locked(self._locked, self._cursor_inside(), time.monotonic())
        )
        logger.info("快捷菜单锚点位置已%s", "锁定" if self._locked else "解锁")
        self.update()

    # ---- 鼠标交互 -----------------------------------------------------------

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            event.accept()
            return
        self._press_global = QPoint(event.globalPosition().toPoint())
        self._press_monotonic = time.monotonic()
        self._dragging = False
        if not self._locked:
            # 解锁态：先记录抓取点，位移超过容差才真正进入拖动（死区防手抖）
            self._drag_grab = self._press_global - self.geometry().topLeft()
        event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if not self._dragging:
            if self._locked or self._press_global is None:
                event.accept()
                return
            moved = event.globalPosition().toPoint() - self._press_global
            if abs(moved.x()) <= CLICK_MOVE_TOLERANCE and abs(moved.y()) <= CLICK_MOVE_TOLERANCE:
                event.accept()  # 死区内：不移动（单击手抖不挪锚点）
                return
            self._dragging = True
        # 越过死区那一帧按累计位移移动：抓取点与按下时一致，不产生额外偏移
        self.move(event.globalPosition().toPoint() - self._drag_grab)
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        press_global = self._press_global
        press_monotonic = self._press_monotonic
        self._press_global = None
        self._press_monotonic = None
        self._dragging = False
        if event.button() != Qt.MouseButton.LeftButton:
            event.accept()
            return
        if press_global is None:
            event.accept()
            return
        moved = event.globalPosition().toPoint() - press_global
        if abs(moved.x()) > CLICK_MOVE_TOLERANCE or abs(moved.y()) > CLICK_MOVE_TOLERANCE:
            event.accept()  # 移动过 = 拖动，不算单击
            return
        if time.monotonic() < self._suppress_click_until:
            logger.debug("快捷菜单锚点单击被抑制（双击余波窗口内）")
            event.accept()
            return
        if not self._locked:
            # 解锁态单击不动作：该状态只用于拖动摆放，双击回锁后再单击开菜单
            logger.debug("快捷菜单锚点解锁态单击：不动作")
            event.accept()
            return
        # 锁定态单击：记录本次按下的位置/时刻供宿主判定菜单外第二击，再立即
        # 开合菜单（保持单击即时性；重复点击由 AnchorContextMenu 精确记录）
        self._last_click_press_global = QPoint(press_global)
        self._last_click_press_monotonic = press_monotonic
        logger.debug("快捷菜单锚点单击：请求开合快捷菜单")
        if callable(self._on_toggle_menu):
            self._on_toggle_menu()
        event.accept()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        """双击切换锁定态（解锁态走原生 DClick；锁定态由宿主兜底判定）。

        解锁态第一击不弹菜单，Qt 原生 DClick 可达，切换干净无闪烁；锁定态
        第一击会弹菜单、第二击被菜单吞掉，由宿主用 :func:`is_anchor_reclick`
        判定（菜单仍会开合一次，属已接受的取舍）。本处理器同时覆盖菜单未
        弹出等边缘时序。
        """
        self._dragging = False  # 双击的第二次按下可能顺带进入拖动，直接取消
        self._press_global = None
        self._press_monotonic = None
        self._suppress_click_until = time.monotonic() + CLICK_SUPPRESS_SECONDS
        self.toggle_lock()
        event.accept()

    # ---- 锁定态自动隐藏（轮询 + enter/leave 双通道，状态机见 AnchorAutoHidePolicy） ----

    def _make_auto_hide_timer(self, interval_ms: int, on_tick) -> QTimer:
        """默认 Qt 定时器工厂（可经构造参数 timer_factory 注入替身离线测试）。"""
        timer = QTimer(self)
        timer.setInterval(interval_ms)
        timer.timeout.connect(on_tick)
        return timer

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        # 轮询随首次显示启动后不再停（自动隐藏期间靠它检测进入唤醒）
        if not self._auto_hide_polling:
            self._auto_hide_polling = True
            self._auto_hide_timer.start()
            logger.debug("快捷菜单锚点自动隐藏轮询已启动（%dms）", AUTO_HIDE_POLL_INTERVAL_MS)

    def closeEvent(self, event) -> None:  # noqa: N802
        super().closeEvent(event)
        # 销毁路径：彻底停止轮询（杜绝「窗口已销毁但定时器仍触发」；
        # QTimer 挂在窗口下随销毁级联，双保险）
        if self._auto_hide_polling:
            self._auto_hide_polling = False
            self._auto_hide_timer.stop()
            logger.debug("快捷菜单锚点关闭：自动隐藏轮询已停止")

    def enterEvent(self, event) -> None:  # noqa: N802
        super().enterEvent(event)
        self._apply_auto_hide(True)

    def leaveEvent(self, event) -> None:  # noqa: N802
        super().leaveEvent(event)
        self._apply_auto_hide(False)

    def _auto_hide_tick(self) -> None:
        """轮询判定：隐藏后窗口收不到鼠标事件，进入唤醒只经此处。"""
        if not self._auto_hide_polling:
            return  # close 后替身手动触发 on_tick 也不得再改状态
        self._apply_auto_hide(self._cursor_inside())

    def _cursor_inside(self) -> bool:
        """光标是否在锚点几何内（Qt 全局逻辑坐标，与 geometry() 同口径）。"""
        return self.geometry().contains(self._cursor_pos())

    def _apply_auto_hide(self, inside: bool) -> None:
        """按当前“光标是否在窗口内”执行状态机给出的显隐动作。"""
        self._apply_auto_hide_action(self._auto_hide.poll(inside, time.monotonic()))

    def _apply_auto_hide_action(self, action: str | None) -> None:
        """把状态机动作落为 show()/hide()（仅状态变化时打日志，不刷屏）。"""
        if action == ACTION_SHOW:
            logger.info("快捷菜单锚点自动显示（锁定态，光标进入范围）")
            self.show()
        elif action == ACTION_HIDE:
            logger.info("快捷菜单锚点自动隐藏（锁定态，光标离开满 %gs）", AUTO_HIDE_AFTER_SECONDS)
            self.hide()

    # ---- 渲染 ---------------------------------------------------------------

    def resizeEvent(self, event) -> None:  # noqa: N802
        """窗口尺寸变化（layout 恢复直径）：图标按新尺寸矢量重渲染。"""
        super().resizeEvent(event)
        self._render_icon()

    def _render_icon(self) -> None:
        """按当前直径矢量渲染设置图标（QSvgRenderer；失败置 None 降级）。"""
        self._icon_pixmap = None
        if not _HAS_QTSVG:
            logger.debug("QtSvg 不可用，锚点图标降级为纯圆形底")
            return
        size = icon_size_for(self._diameter)
        try:
            renderer = QSvgRenderer(ANCHOR_ICON_PATH.read_bytes())
        except Exception as exc:  # 文件缺失等：降级纯圆形底，不抛出
            logger.debug("锚点图标加载失败（%s）：%s", ANCHOR_ICON_PATH, exc)
            return
        if not renderer.isValid():
            logger.debug("锚点图标 SVG 无效，降级为纯圆形底")
            return
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        renderer.render(painter)
        painter.end()
        self._icon_pixmap = pixmap

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect()
        # 全窗垫底（alpha≥1）：圆形四角不存在全透明像素，命中测试不穿透
        underlay = QColor(ANCHOR_FILL_COLOR)
        underlay.setAlpha(CORNER_UNDERLAY_ALPHA)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(underlay)
        painter.drawRect(rect)
        # 圆形半透明底
        painter.setBrush(QColor(ANCHOR_FILL_COLOR))
        painter.drawEllipse(rect.adjusted(1, 1, -1, -1))
        # 解锁态虚线描边提示可拖动（锁定态无描边）
        if not self._locked:
            pen = QPen(UNLOCKED_BORDER_COLOR)
            pen.setWidth(UNLOCKED_BORDER_WIDTH)
            pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(rect.adjusted(1, 1, -1, -1))
        # 图标居中（尽量覆盖满窗口，不超出）
        if self._icon_pixmap is not None:
            size = self._icon_pixmap.width()
            painter.drawPixmap(
                (self._diameter - size) // 2,
                (self._diameter - size) // 2,
                self._icon_pixmap,
            )
