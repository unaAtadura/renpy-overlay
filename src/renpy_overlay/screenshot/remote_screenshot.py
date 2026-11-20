"""遥控截图控制器：快捷键模式期间的 A/B 小圆窗生命周期与"装填"状态机。

需求（future_遥控截图功能）：点击截图遮挡屏幕、快捷键截图无法用鼠标，
本功能提供折中的第三种截图方式：

- 进入快捷键模式（配置开关开启时）生成窗口 A（触发器）与 B（瞄准器），
  退出即销毁；与快捷键模式主开关相互独立（主开关关闭时功能正常工作）；
- 窗口 B 拖入"已双击锁定的截图区域"变为正方形（边框色 = 该区域窗口的
  边框色）即装填完成；拖入未锁定区域不变换；与多个区域相交时第一个进入
  的驻留生效、不响应后续进入的区域，离开后恢复圆形；
- 窗口 A 左键单击 → 存在已装填瞄准器则按截图区域创建序批量触发截图
  翻译（走宿主入口：在途互斥、既有提示、隐藏/抓屏/恢复时序全部复用；
  多装填为批量串行编排，单装填与原有单窗口入口逐行为一致）；未装填忽略。

多瞄准器（remote_screenshot_aimer_count，默认 1）：瞄准器数量可配置，
每个瞄准器各自装填**不同**截图区域——互斥规则"同区域先到先得"
（:func:`plan_arm_assignments` 纯函数：驻留保持 → B 创建序抢占 →
区域创建序破平），命中已被其他瞄准器占用的区域时保持圆形并记日志。
单装填（数量 1）与改造前行为逐行为一致（同一条代码路径，仅数据结构
从单值换为长度 1 的列表）。

遥控器自动化（future_截图翻译功能补充_遥控截图自动化）：宿主经
attach_automation 注入自动化控制器后，本控制器把 A 单击与 B 装填变化
转发给它（自动化开启时接管 A 单击的首轮/重启轮语义），并管理「隐藏
遥控器」的用户级显隐（show_windows 尊重，防手动抓屏把 A/B 放出来）。
显隐初值取配置 ``remote_screenshot_hide``：true 时进入快捷键模式生成
A/B 后保持隐藏（快捷菜单初始「显示遥控器」），此后以用户操作为准。

显隐三态（需求：自动化截图前自动隐藏瞄准器 B，修订原 A4「全程不隐藏」
决议——手动拖动 B 引起的画面变化会污染感知签名与缓存命中判定）：
全部显示 / 全部隐藏 / 仅瞄准器隐藏。自动化每次抓屏前经
:meth:`hide_arm_window` 隐藏 B（仅 B，A 保持可见作缓存错误命中时的手动
兜底），且不得自动恢复（防反复隐藏/显示的爆闪）；用户「显示遥控器」
= 全部显示并清除中间态，「隐藏遥控器」= 全部隐藏。决策抽为纯函数
:func:`resolve_window_visibility` 便于离线单测。

与截图窗口池的隔离（同 mouse_lock 约定）：A/B 由本控制器自持，不进
QuickMenu 截图窗口池 —— lock_layout / unlock_layout / locked_windows /
close_all 均不触及本功能窗口。

坐标系：相交检测在 Qt 全局逻辑坐标（B 的 geometry() vs 截图窗口
geometry()，快捷键模式下窗口隐藏但几何保留）。

可测逻辑（相交判定、多瞄准器装填仲裁）抽为模块级纯函数；控制器测试经
构造注入 stub 窗口工厂与屏幕中心源，不构造真实 QWidget（见
tests/test_remote_screenshot.py）。
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from functools import partial

logger = logging.getLogger("renpy_overlay.screenshot.remote_screenshot")

#: A/B 初始摆放间隔（像素）：主屏可用区中心左右并排（需求未指定位置，默认值）
INITIAL_GAP = 20

Rect = tuple[int, int, int, int]  # (x, y, w, h)，Qt 全局逻辑坐标


def window_rect(window) -> Rect:
    """窗口对象的 Qt 全局逻辑矩形（鸭子类型：geometry() 的 x/y/width/height）。"""
    geo = window.geometry()
    return (geo.x(), geo.y(), geo.width(), geo.height())


def rects_intersect(a: Rect, b: Rect) -> bool:
    """两个 (x, y, w, h) 矩形是否相交（纯函数；仅贴边相触不算相交）。"""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


def plan_arm_assignments(
    armed_rects: Sequence[Rect],
    candidates: Sequence[tuple[Rect, object]],
    current_targets: Sequence[object | None],
) -> list[object | None]:
    """多瞄准器装填仲裁（纯函数）：同区域互斥"先到先得"。

    ``armed_rects`` / ``current_targets`` 按瞄准器（B）创建序对齐；
    ``candidates`` 按截图区域窗口创建序（锁定序）。仲裁规则：

    ① 驻留保持：当前装填目标仍在候选中且与该 B 相交 → 驻留不响应后续
       进入的区域（先到先得；单瞄准器下与原 :func:`resolve_armed` 决策
       逐一等价）；
    ② 未驻留 B 按 B 创建序抢占第一个相交且未被其他瞄准器占用的候选；
    ③ 其余返回 None（恢复圆形）。

    返回与 ``armed_rects`` 等长的装填结果列表。释放联动：任一 B 解除
    驻留后，重估全量时其他悬停在该区域上的 B 可抢占（由控制器在拖拽
    回调中全量重估实现）。
    """
    assignments: list[object | None] = [None] * len(armed_rects)
    occupied: set[int] = set()
    # ① 驻留保持（先到先得）：current 不在候选（目标失效）→ 解除进入重选
    for index, (b_rect, current) in enumerate(zip(armed_rects, current_targets, strict=True)):
        if current is None:
            continue
        for rect, window in candidates:
            if window is current:
                if rects_intersect(b_rect, rect):
                    assignments[index] = current
                    occupied.add(id(current))
                break  # 已离开驻留区域或目标失效：进入下方重新选择
    # ② 未驻留 B 按 B 创建序抢占：跳过已被占用的候选（同区域互斥）
    for index, b_rect in enumerate(armed_rects):
        if assignments[index] is not None:
            continue
        for rect, window in candidates:
            if id(window) in occupied:
                continue
            if rects_intersect(b_rect, rect):
                assignments[index] = window
                occupied.add(id(window))
                break
    return assignments


def resolve_window_visibility(
    user_hidden: bool,
    arm_hidden: bool,
) -> tuple[bool, bool]:
    """遥控器 A/B 显隐三态决策（纯函数，离线单测用）。

    返回 ``(显示A, 显示B)``：

    - 用户「隐藏遥控器」（``user_hidden``）→ 全部隐藏；
    - 自动化「仅瞄准器隐藏」（``arm_hidden``）→ A 保持可见（缓存错误命中
      时用户单击 A 触发截图翻译的手动兜底），B 隐藏；
    - 其余 → 全部显示。
    """
    if user_hidden:
        return False, False
    return True, not arm_hidden


def _default_window_factory(kind: str, diameter: int, on_event) -> object:
    """真实窗口工厂：kind 为 "A" 触发器 / "B" 瞄准器（惰性导入便于离线测试）。"""
    from .remote_screenshot_window import RemoteArmWindow, RemoteTriggerWindow

    if kind == "A":
        return RemoteTriggerWindow(diameter, on_click=on_event)
    return RemoteArmWindow(diameter, on_drag_move=on_event)


def _default_screen_center() -> tuple[int, int]:
    """主屏可用区域中心（避开任务栏）；无屏回退 (400, 300)（同 QuickMenu 约定）。"""
    from PyQt6.QtWidgets import QApplication  # noqa: PLC0415 - 惰性导入

    screen = QApplication.primaryScreen()
    if screen is not None:
        geo = screen.availableGeometry()
        return geo.center().x(), geo.center().y()
    return 400, 300


class RemoteScreenshotController:
    """遥控截图控制器：A/B 窗口生命周期 + B 的装填状态 + A 的触发分发。

    构造注入（同 QuickMenu/HotkeyMode 的宿主能力注入约定，不依赖宿主类型）：

    - ``locked_windows_provider``：返回全部双击锁定截图窗口
      （QuickMenu.locked_windows，栈序 = 创建序，含边框色可作目标标识）；
    - ``trigger``：批量截图翻译入口（宿主 request_screenshot_translation_batch，
      len==1 时与原单窗口入口逐行为一致；含抓屏锁/域容量与既有提示规则——
      本控制器不重复实现）；
    - ``window_factory`` / ``screen_center_provider``：窗口工厂与屏幕中心
      源（离线测试注入 stub，缺省为真实实现）；
    - ``user_hidden``：「隐藏遥控器」用户级显隐初值（config.
      remote_screenshot_hide；true 时 A/B 生成后保持隐藏，此后以用户操作为准）；
    - ``aimer_count``：瞄准器数量（config.remote_screenshot_aimer_count，
      构造期注入改后需重启；防御性钳制下限 1）。

    仅 Qt 主线程使用。
    """

    def __init__(
        self,
        enable: bool,
        diameter_a: int,
        diameter_b: int,
        locked_windows_provider: Callable[[], list],
        trigger: Callable[[list], None] | None = None,
        window_factory: Callable[[str, int, object], object] | None = None,
        screen_center_provider: Callable[[], tuple[int, int]] | None = None,
        user_hidden: bool = False,
        aimer_count: int = 1,
    ) -> None:
        self._enable = bool(enable)
        self._diameter_a = int(diameter_a)
        self._diameter_b = int(diameter_b)
        self._locked_windows_provider = locked_windows_provider
        self._trigger = trigger
        self._window_factory = window_factory or _default_window_factory
        self._screen_center = screen_center_provider or _default_screen_center
        self._window_a: object | None = None
        # 瞄准器窗口组（创建序；数量 = aimer_count，单装填时长度 1）
        self._windows_b: list[object] = []
        # 每 B 当前装填的截图窗口（下标对齐 _windows_b；None = 圆形未装填）。
        # 同区域互斥由 plan_arm_assignments 保证：任一区域至多被一个 B 装填
        self._armed_targets: list[object | None] = []
        # 每 B 上次「命中但被占用」的区域（占用拒绝 INFO 日志的去抖基准）
        self._rejected_regions: list[object | None] = []
        # 遥控器自动化控制器（宿主经 attach_automation 注入；未注入时全部旁路）
        self._automation = None
        # 「隐藏遥控器」的用户级显隐态：抓屏恢复 show_windows 时尊重（不放出）；
        # 初值取配置 remote_screenshot_hide（true 时生成后保持隐藏，此后以用户操作为准）
        self._user_hidden = bool(user_hidden)
        # 「仅瞄准器隐藏」中间态（自动化截图前自动置位，用户「显示遥控器」
        # 清除）：只影响 B 的显示，不改装填状态/命中区域/自动化周期；隐藏
        # 后不自动恢复（防反复隐藏/显示的爆闪，须用户手动恢复）
        self._arm_hidden = False
        self._aimer_count = max(1, int(aimer_count))

    def attach_automation(self, automation) -> None:
        """注入遥控器自动化控制器（A 单击接管与 B 装填变化转发；同宿主附着约定）。"""
        self._automation = automation

    @property
    def windows_created(self) -> bool:
        """A/B 是否已生成（自动化开启前提：快捷键模式开启中）。"""
        return self._window_a is not None or bool(self._windows_b)

    @property
    def user_hidden(self) -> bool:
        """A/B 是否被用户隐藏（「隐藏遥控器」菜单态，自动化控制器文案用）。"""
        return self._user_hidden

    def set_user_hidden(self, hidden: bool) -> None:
        """「隐藏遥控器/显示遥控器」：用户级显隐（自动化继续运行，需求决议 A6）。

        菜单点击后的显隐以本入口为准，配置初值仅在控制器构造时生效一次。
        「隐藏遥控器」= 全部隐藏；「显示遥控器」= 全部显示并清除自动化的
        「仅瞄准器隐藏」中间态（需求：显示即全显示，用户最多点击两次达到
        期望效果）。注意：清除中间态后，自动化周期若在运行，下一轮截图
        会再次隐藏 B——需 B 常显应先关闭自动化。
        """
        self._user_hidden = bool(hidden)
        self._arm_hidden = False  # 用户接管显隐：清除自动化中间态
        if self._user_hidden:
            self.hide_windows()
        else:
            self.show_windows()

    def hide_arm_window(self) -> None:
        """自动化截图开始前隐藏瞄准器 B（仅 B；触发器 A 保持可见）。

        由自动化控制器在每轮抓屏前调用（含首轮与周期）：只影响 B 的显示
        ——装填状态、命中区域（Qt 隐藏不破坏 geometry，相交判定照常）、
        自动化周期与缓存逻辑全部不变；隐藏后**不自动恢复**（防止反复
        隐藏/显示的爆闪），须用户点击「显示遥控器」手动恢复（该点击清除
        本状态并全量显示）。幂等：已是中间态时 no-op，不重复 hide 刷日志。
        """
        if self._arm_hidden:
            return
        self._arm_hidden = True
        for window_b in self._windows_b:
            window_b.hide()
        logger.info("遥控截图：已隐藏瞄准器 B（触发器 A 保持可见；「显示遥控器」可恢复）")

    def set_trigger_settle(self, active: bool) -> None:
        """停顿（稳定观察）视觉提示开关（自动化控制器回调）：转发触发器 A。

        窗口未生成时 no-op（销毁竞态安全）；仅影响 A 的叠加图标绘制与旋转
        动画，不触碰点击/拖拽/装填逻辑、显隐三态与自动化状态。
        """
        if self._window_a is not None:
            self._window_a.set_settle(active)

    # ---- 快捷键模式生命周期（HotkeyMode 模式开/关时通知） ---------------------

    def on_hotkey_mode_changed(self, enabled: bool) -> None:
        """快捷键模式开/关：生成/销毁 A/B（幂等；配置开关关闭时不生成）。

        生成受用户级显隐约束（remote_screenshot_hide=true 时不自动显示，
        见 :meth:`_create_windows`）；重建沿用最近用户态（以用户操作为准）。
        """
        if enabled:
            if not self._enable:
                logger.info("遥控截图开关已关闭，进入快捷键模式不生成窗口 A/B")
                return
            if self._window_a is not None or self._windows_b:
                return  # 幂等：已生成
            self._create_windows()
        else:
            if self._automation is not None:
                # 遥控器自动化：A/B 随模式退出销毁，自动化复位为关（用户决议 A3）
                self._automation.on_hotkey_mode_changed(False)
            # 自动化复位连带清除「仅瞄准器隐藏」中间态：重建后 B 的显隐由
            # 用户态（remote_screenshot_hide/最近操作）决定，与改动前一致
            self._arm_hidden = False
            self._destroy_windows()

    def _create_windows(self) -> None:
        self._window_a = self._window_factory("A", self._diameter_a, self.on_trigger_requested)
        # 瞄准器逐个创建：拖拽回调携带 B 下标（全量仲裁用），单装填下与原
        # 无参回调行为一致
        self._windows_b = [
            self._window_factory("B", self._diameter_b, partial(self.update_arm_state, index))
            for index in range(self._aimer_count)
        ]
        self._armed_targets = [None] * len(self._windows_b)
        self._rejected_regions = [None] * len(self._windows_b)
        show_a, show_b = resolve_window_visibility(self._user_hidden, self._arm_hidden)
        if show_a:
            self._window_a.show()  # 先 show 再定位（Qt 渲染管线要求，同 QuickMenu）
        if show_b:
            for window_b in self._windows_b:
                window_b.show()
        self._place_windows()
        label = "A/B" if len(self._windows_b) == 1 else f"A/B×{len(self._windows_b)}"
        logger.info(
            "遥控截图窗口 %s 已生成（直径 %d/%d，%s）",
            label,
            self._diameter_a,
            self._diameter_b,
            "保持隐藏（remote_screenshot_hide）" if self._user_hidden else "已显示",
        )

    def _destroy_windows(self) -> None:
        self._armed_targets = []
        self._rejected_regions = []
        if self._window_a is None and not self._windows_b:
            return
        for window in (self._window_a, *self._windows_b):
            if window is not None:
                window.close()
                window.deleteLater()
        self._window_a = None
        self._windows_b = []
        logger.info("遥控截图窗口 A/B 已销毁")

    def _place_windows(self) -> None:
        """A + 全部瞄准器以主屏可用区中心为基准水平一排（A 左 B 右，INITIAL_GAP 间隔）。"""
        if self._window_a is None or not self._windows_b:
            return
        windows = [self._window_a, *self._windows_b]
        cx, cy = self._screen_center()
        rects = [window_rect(window) for window in windows]
        total = sum(rect[2] for rect in rects) + INITIAL_GAP * (len(windows) - 1)
        x = cx - total // 2
        for window, rect in zip(windows, rects, strict=True):
            window.move(x, cy - rect[3] // 2)
            x += rect[2] + INITIAL_GAP

    # ---- B 的装填状态机（B 拖拽移动时回调） -----------------------------------

    def update_arm_state(self, index: int = 0) -> None:
        """瞄准器拖拽移动后重估装填状态（全量仲裁：驻留/抢占/释放联动）。

        候选现取自锁定窗口列表（防御状态漂移）；仲裁由
        :func:`plan_arm_assignments` 全量重估（任一 B 释放区域后，悬停在
        该区域上的其他 B 可在本次重估中抢占）。未变化时无副作用（不刷
        set_armed、不转发自动化、不刷日志）。
        """
        if not self._windows_b:
            return
        candidates = [(window_rect(window), window) for window in self._locked_windows_provider()]
        armed_rects = [window_rect(window_b) for window_b in self._windows_b]
        assignments = plan_arm_assignments(armed_rects, candidates, self._armed_targets)
        self._apply_arm_assignments(assignments, candidates)

    def _apply_arm_assignments(
        self,
        assignments: list[object | None],
        candidates: list[tuple[Rect, object]],
    ) -> None:
        """应用仲裁结果：逐 B 差分更新装填态并转发自动化；附带占用拒绝日志。

        占用拒绝：B 未装填但与某候选相交，而该候选已被其他 B 装填
        （先到先得）——以「该 B 被拒区域变化」为界记一次 INFO（拖拽
        过程中不刷屏）。
        """
        for index, target in enumerate(assignments):
            if target is self._armed_targets[index]:
                continue
            self._armed_targets[index] = target
            color = target.border_color if target is not None else None
            self._windows_b[index].set_armed(color)
            if self._automation is not None:
                # 装填变化转发：自动化控制器据此停止/恢复周期并压制提示框
                self._automation.on_armed_changed(target)
            if target is not None:
                logger.debug(
                    "遥控截图瞄准器 B%d 已装填截图窗口（边框色 %s）", index + 1, color.name()
                )
            else:
                logger.debug("遥控截图瞄准器 B%d 已解除装填，恢复圆形", index + 1)
        self._log_rejected_regions(assignments, candidates)

    def _log_rejected_regions(
        self,
        assignments: list[object | None],
        candidates: list[tuple[Rect, object]],
    ) -> None:
        """命中区域被其他瞄准器占用时记一次 INFO（以被拒区域变化为界防刷屏）。"""
        occupied_ids = {id(target) for target in assignments if target is not None}
        for index, window_b in enumerate(self._windows_b):
            if assignments[index] is not None:
                self._rejected_regions[index] = None
                continue
            rejected = None
            for rect, window in candidates:
                if id(window) in occupied_ids and rects_intersect(window_rect(window_b), rect):
                    rejected = window
                    break
            if rejected is not self._rejected_regions[index]:
                self._rejected_regions[index] = rejected
                if rejected is not None:
                    logger.info(
                        "遥控截图瞄准器 B%d 命中的截图区域已被其他瞄准器占用，"
                        "保持未装填（同区域先到先得）",
                        index + 1,
                    )

    def _disarm(self, index: int) -> None:
        """解除单个瞄准器装填（恢复圆形 + 转发自动化；目标失效回收用）。"""
        self._armed_targets[index] = None
        self._windows_b[index].set_armed(None)
        if self._automation is not None:
            self._automation.on_armed_changed(None)

    def collect_armed_regions(self) -> list[object]:
        """当前全部装填目标（按截图区域窗口创建序排序；就地回收失效目标）。

        锁定列表栈序 = 创建序，故过滤结果的顺序即区域创建序（宿主批量
        翻译的处理顺序）。装填目标已不在锁定列表（窗口销毁）时就地解除
        装填恢复圆形并记日志——避免触发后宿主才因销毁竞态失败的滞后报错。
        """
        locked = self._locked_windows_provider()
        locked_ids = {id(window) for window in locked}
        for index, target in enumerate(self._armed_targets):
            if target is not None and id(target) not in locked_ids:
                logger.info("遥控截图瞄准器 B%d 的装填目标已销毁，解除装填恢复圆形", index + 1)
                self._disarm(index)
        armed_ids = {id(target) for target in self._armed_targets if target is not None}
        return [window for window in locked if id(window) in armed_ids]

    # ---- A 的触发分发（A 左键单击回调） ---------------------------------------

    def on_trigger_requested(self) -> None:
        """窗口 A 左键单击：全部已装填瞄准器按区域创建序批量触发截图翻译。

        目标清单经 :meth:`collect_armed_regions` 取得（创建序 + 失效回收）；
        未装填忽略。自动化开启时单击交给自动化控制器（首轮/重启一轮语义，
        用户决议 A5，多瞄准器为批量轮）；关闭时走宿主批量入口（len==1 与
        既有单窗口入口逐行为一致：抓屏锁/域容量、既有提示、隐藏/抓屏/恢复
        时序全部复用）。抓屏锁与批次域容量由宿主负责（批次域单飞、批次内
        区域并发），本控制器不重复实现。
        """
        targets = self.collect_armed_regions()
        if not targets:
            logger.info("遥控截图：没有已装填的瞄准器，忽略截图翻译请求")
            return
        if self._automation is not None and self._automation.enabled:
            self._automation.on_trigger_clicked(targets)
            return
        if callable(self._trigger):
            self._trigger(targets)

    # ---- 截图期间隐藏/恢复与置顶/退出清理（宿主时序调用） -----------------------

    def hide_windows(self) -> None:
        """抓屏前隐藏 A 与全部瞄准器（需求：截图时 A 和 B 都隐藏）；未生成时 no-op。"""
        if self._window_a is not None:
            self._window_a.hide()
        for window_b in self._windows_b:
            window_b.hide()

    def show_windows(self) -> None:
        """抓屏后恢复显示（不受布局锁定分支影响）；未生成时 no-op。

        显隐按 :func:`resolve_window_visibility` 决策：用户「隐藏遥控器」
        期间不放出（尊重用户态，防止一次手动抓屏把用户刻意隐藏的 A/B 放
        出来）；「仅瞄准器隐藏」中间态下只恢复 A——自动化隐藏 B 后不得
        自动恢复（防反复隐藏/显示的爆闪，须用户「显示遥控器」手动恢复）。
        """
        show_a, show_b = resolve_window_visibility(self._user_hidden, self._arm_hidden)
        if show_a and self._window_a is not None:
            self._window_a.show()
        if show_b:
            for window_b in self._windows_b:
                window_b.show()

    def managed_windows(self) -> list[object]:
        """A/B 窗口对象清单（已创建者，A 先全部 B 后；托盘显隐快照与恢复用）。

        返回真实窗口对象（鸭子协议 isVisible/hide/show），调用方逐窗
        处理显隐——尊重/修改 user_hidden 的语义不经由此处（托盘快照以
        isVisible 实测为准，user_hidden 的 A/B 本就不可见、不会被恢复）。
        未生成时返回空列表。
        """
        windows = (
            [self._window_a, *self._windows_b]
            if self._window_a is not None
            else list(self._windows_b)
        )
        return [window for window in windows if window is not None]

    def reassert_topmost(self) -> None:
        """把 A/B 重新压回最顶层（对抗独占全屏被激活时的覆盖）。"""
        from .. import win32api  # 局部导入：仅 Windows 存在

        for window in (self._window_a, *self._windows_b):
            if window is None:
                continue
            try:
                win32api.set_topmost(window.hwnd)
            except Exception:  # pragma: no cover - 窗口销毁竞态
                return

    def shutdown(self) -> None:
        """宿主退出时调用：级联停止自动化并销毁 A/B（幂等；未生成时无操作）。"""
        if self._automation is not None:
            self._automation.shutdown()
        self._destroy_windows()
