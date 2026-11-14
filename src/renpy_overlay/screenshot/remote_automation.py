"""遥控器自动化:周期截图 + 像素精确哈希变化检测 + 自动翻译的控制器与缓存。

需求（future_截图翻译功能补充_遥控截图自动化）：基于遥控截图实现的自动化
截屏翻译——

- 快捷菜单「遥控器自动化: 关/开」开关：开启前提为 A/B 已生成（快捷键
  模式开启中），否则经宿主提示并保持关闭；退出快捷键模式自动复位为关
  （用户决议 A3：菜单项始终可点 + 点击提示）；
- A（触发器）左键单击启动第一轮截图翻译并进入自动状态；自动状态中再次
  单击 A = 重启一轮（重置基准并立即提交，周期继续，用户决议 A5）；
- B（瞄准器）离开装填区域或切换装填目标 → 停止周期、重置变化状态，等待
  再次点击 A 开始第一轮；
- 周期截图按 ``remote_screenshot_interval``(默认 0.5s)调度,像素精确哈希
  (SHA-256,见 :func:`exact_signature`)比较近两次画面——仅像素完全一致
  才视为同一画面(实验分支:不再容忍屏幕噪点与 OLED 防烧屏像素偏移,
  实机量化其对判变与缓存命中的真实影响),变化才进入翻译流程;
- API 忙碌（任意在途翻译/识曲/对话）期间保持截图变化状态、继续周期截图
  但不再比较；线路通畅后把新的截图先查缓存、未命中才提交（用户决议 A7），
  同时只允许一个在途 API 请求（经宿主互斥槽）；
- 自动化每轮截图开始前隐藏瞄准器 B（仅 B；触发器 A 保持可见作缓存错误
  命中时用户单击 A 的手动兜底）——修订原 A4「全程不隐藏」决议：手动拖动
  B 引起的画面变化会污染判变与缓存命中判定;隐藏后不得自动恢复
  （防反复隐藏/显示的爆闪），须用户点击「显示遥控器」手动恢复；
  「隐藏遥控器」不停止自动化（决议 A6）；
- 译文进内存循环队列缓存(``remote_cache_size_count``,默认 50,仅存精确
  哈希与译文,命中移尾),命中直接上屏(不发 API,自然不重复写库);
  成功翻译与手动截图翻译同规则落库 screenshot.db（库操作在宿主侧）。

【实验分支 feat/exact-hash-experiment】感知签名(32x16 灰度均值网格 +
阈值相似判定)整体替换为像素精确哈希(原始像素字节 SHA-256,见
:func:`exact_signature`),仅像素完全一致才视为同一画面;dev 分支保留
感知签名基线,本分支不合并即可整体回滚,用于实机对照量化两方案的判变
行为与两级缓存命中率差异。

与宿主的边界(同 RemoteScreenshotController 的注入约定):本控制器不依赖
宿主类型，忙碌查询 / 翻译提交 / 上屏 / 提示 / 提示框压制 / A-B 显隐全部经
构造回调注入，离线测试用 stub 替身（tests/test_remote_automation.py）。
仅 Qt 主线程使用（QTimer 调度与全部回调同线程）。
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable

from PIL import Image

logger = logging.getLogger("renpy_overlay.screenshot.remote_automation")

# ---- 菜单文案（需求给定措辞，QuickMenu 按控制器状态选用） -----------------------

REMOTE_AUTO_OFF_TEXT = "遥控器自动化: 关"
REMOTE_AUTO_ON_TEXT = "遥控器自动化: 开"
REMOTE_HIDE_TEXT = "隐藏遥控器"
REMOTE_SHOW_TEXT = "显示遥控器"

#: 快捷键模式未开启时点击菜单项的提示（用户决议 A3：始终可点 + 点击提示）
MSG_NEED_HOTKEY_MODE = "请先开启快捷键模式"

# ---- 像素精确哈希(实验分支:替代 dev 的网格感知签名) --------------------------

Rect = tuple[int, int, int, int]  # (left, top, right, bottom),物理像素
Signature = str  # 精确哈希:原始像素字节 SHA-256 hex digest(64 字符)


def exact_signature(image: Image.Image) -> Signature:
    """像素精确哈希:``mode|宽x高|`` 前缀 + 原始像素字节的 SHA-256(纯函数)。

    对 ``Image.tobytes()`` 无损原始字节做 SHA-256,前缀附带图像模式与尺寸
    防跨分辨率/跨模式字节流碰撞;仅像素完全一致才得到相同签名。与 dev 的
    感知签名(32x16 灰度均值网格 + 阈值相似,容忍噪点/像素偏移)不同,
    屏幕噪点、防烧屏偏移、逐帧动画都会产生不同哈希——本分支实验正是要
    实机量化该差异对判变与两级缓存命中的真实影响(1878x288 RGB 约 1.6MB,
    单次 SHA-256 毫秒级,0.5s 周期无压力)。
    """
    payload = (
        f"{image.mode}|{image.width}x{image.height}|".encode("ascii")
        + image.tobytes()
    )
    return hashlib.sha256(payload).hexdigest()


def signature_to_bytes(signature: Signature) -> bytes:
    """签名序列化:hex digest → 32 字节(持久化存储与 SQL 参数,纯函数)。"""
    return bytes.fromhex(signature)


# ---- 持久化缓存参数(feat/remote-cache-persist;精确哈希下仅剩水位淘汰) --------

#: 水位淘汰:缓存条数超过容量上限时一次性采样删除至上限的 95%(下轮写入再
#: 触发自愈),避免逐条触发的高频全表扫描;单次淘汰量约容量的 5%。
CACHE_PRUNE_WATERMARK_RATIO = 0.95
#: 冷端候选比例:随机采样仅在按 updated_ts 最旧的该比例条目内进行——最新
#: 条目结构性免疫误删,被命中刷新过的条目移出候选区(顺序重玩轨迹 100%
#: 保护),冷区段仍被均匀稀释(消除 FIFO/LRU 的「整章归零」方向性缺陷)。
CACHE_PRUNE_CANDIDATE_FRACTION = 0.5


class RemoteAutoCache:
    """自动化翻译的内存循环队列缓存:仅存(精确哈希, 译文),命中移尾。

    需求:新内容顶掉最早内容;翻译成功时添加到队列末尾;缓存命中时把
    命中条目移动到队列末尾。容量下限 1(配置层已做非法值回退,此处防御
    再钳制)。仅进程内存,不持久化、不含图像数据(每条签名 64 字符 hex)。
    """

    def __init__(self, capacity: int) -> None:
        self._capacity = max(1, int(capacity))
        self._entries: list[tuple[Signature, str]] = []  # 队首最早 → 队尾最新

    @property
    def capacity(self) -> int:
        return self._capacity

    def __len__(self) -> int:
        return len(self._entries)

    def put(self, signature: Signature, text: str) -> None:
        """翻译成功写入队尾；超出容量则淘汰队首（新顶旧）。"""
        self._entries.append((str(signature), str(text)))
        while len(self._entries) > self._capacity:
            self._entries.pop(0)
            logger.debug("遥控器自动化缓存已满，淘汰最早条目（容量 %d）", self._capacity)

    def lookup(self, signature: Signature) -> str | None:
        """按精确哈希命中(像素完全一致):返回译文并把命中条目移至队尾;未命中返回 None。"""
        for index, (known, text) in enumerate(self._entries):
            if known == signature:
                self._entries.append(self._entries.pop(index))
                logger.debug("遥控器自动化缓存命中（命中条目已移至队尾）")
                return text
        return None


# ---- 默认实现（惰性导入，便于离线测试注入替身） ----------------------------------


def _default_timer_factory(interval_ms: int, on_tick: Callable[[], None]) -> object:
    """真实计时器工厂：QTimer 周期触发（主线程事件循环驱动）。"""
    from PyQt6.QtCore import QTimer  # noqa: PLC0415 - 惰性导入

    timer = QTimer()
    timer.setInterval(int(interval_ms))
    timer.timeout.connect(on_tick)
    return timer


def _default_bbox_provider(window) -> Rect:
    """装填目标 → 截图区域 ltrb（物理像素，与手动截图翻译入口同源）。"""
    from .. import win32api  # noqa: PLC0415 - 局部导入：仅 Windows 存在

    return win32api.window_rect(window.hwnd)


def _default_capture(bbox: Rect) -> Image.Image:
    """真实截图函数：屏幕物理像素区域 → PIL Image（同 capture.capture_region）。"""
    from .capture import capture_region  # noqa: PLC0415 - 惰性导入

    return capture_region(bbox)


class RemoteAutomationController:
    """遥控器自动化控制器：开关状态机 + 周期调度 + 缓存命中分发。

    状态机（用户决议与需求逐条对应）::

        closed（开关关）
          ├─ 菜单「开」（A/B 已生成）→ ready（能力激活，不启动周期）
          └─ 菜单「开」（A/B 未生成）→ 提示并保持 closed
        ready（开关开、等待 A 点击）
          └─ A 左键单击 → 第一轮截图翻译（建立基准）→ auto
        auto（周期运行）
          ├─ B 离开/切换装填区域 → 停止周期、重置变化状态 → ready
          ├─ A 左键单击 → 重启一轮（重置基准并立即提交，周期继续）
          ├─ 装填目标销毁 → 安全停止 → ready
          └─ 菜单「关」→ closed（A/B 与单击遥控截图保留）
        快捷键模式退出（任意状态）→ 复位为 closed（决议 A3）

    构造注入（同 QuickMenu/HotkeyMode/RemoteScreenshotController 的宿主
    能力注入约定，不依赖宿主类型）：

    - ``has_windows``：A/B 是否已生成（自动化开启前提）；
    - ``is_busy``：宿主互斥查询（存在任意在途翻译/识曲/对话）；
    - ``display``：译文上屏回调（缓存命中直接显示，不发 API）；
    - ``submit``：翻译提交回调 ``(window, image, signature) -> bool``，返回
      True 表示宿主已受理（进入在途，结果经 :meth:`on_translation_result`
      回执），False 表示宿主忙碌被拒（保持变化状态等待恢复）；
    - ``notify``：标题窗提示回调（如 StreamWindow._update_title）；
    - ``suppress_frame``：提示框单帧压制回调 ``(window, suppressed)``；
    - ``get_windows_hidden`` / ``set_windows_hidden``：A/B 用户级显隐
      （「隐藏遥控器/显示遥控器」，RemoteScreenshotController 提供）；
    - ``hide_arm_before_capture``：每轮抓屏前隐藏瞄准器 B 的回调
      （RemoteScreenshotController.hide_arm_window；修订 A4 决议：手动拖动
      B 的画面变化会污染判变与缓存命中；可选，缺省 None 不隐藏）；
    - ``capture_fn`` / ``bbox_provider`` / ``timer_factory``：截图函数、
      区域换算与计时器工厂（离线测试注入 stub，缺省为真实实现）；
    - ``persistent_lookup`` / ``persistent_put``：数据库持久化缓存查询/写入
      （feat/remote-cache-persist，可选，缺省 None = 不接线 = 行为与纯内存
      时代一致）。查询 ``(signature) -> str | None``（异常由存储层吞噬，
      None = 未命中）；写入 ``(signature, text, region_w, region_h,
      screenshot_id)``（fire-and-forget，失败由存储层降级记日志）。
    """

    def __init__(
        self,
        interval: float,
        cache_size: int,
        *,
        has_windows: Callable[[], bool],
        is_busy: Callable[[], bool],
        display: Callable[[str], None],
        submit: Callable[[object, Image.Image, Signature], bool],
        notify: Callable[[str], None],
        suppress_frame: Callable[[object, bool], None],
        get_windows_hidden: Callable[[], bool],
        set_windows_hidden: Callable[[bool], None],
        hide_arm_before_capture: Callable[[], None] | None = None,
        capture_fn: Callable[[Rect], Image.Image] | None = None,
        bbox_provider: Callable[[object], Rect] | None = None,
        timer_factory: Callable[[int, Callable[[], None]], object] | None = None,
        persistent_lookup: Callable[[Signature], str | None] | None = None,
        persistent_put: Callable[[Signature, str, int | None, int | None, int | None], None] | None = None,
        settle_frames: int = 1,
        settle_callback: Callable[[bool], None] | None = None,
    ) -> None:
        # 注入契约（构造期 fail-fast，同 HotkeyMode 构造校验先例）：宿主误把
        # property 取值当回调传入（如 windows_created 不加括号/不包 lambda）时，
        # 在启动即报错而非等到菜单点击时 TypeError（曾致快捷菜单 CRITICAL）
        for _name, _callback in (
            ("has_windows", has_windows),
            ("is_busy", is_busy),
            ("display", display),
            ("submit", submit),
            ("notify", notify),
            ("suppress_frame", suppress_frame),
            ("get_windows_hidden", get_windows_hidden),
            ("set_windows_hidden", set_windows_hidden),
        ):
            if not callable(_callback):
                raise TypeError(
                    f"RemoteAutomationController 注入参数 {_name} 必须可调用"
                    f"（收到 {type(_callback).__name__}；property 取值需包 lambda）"
                )
        # 周期下限 100ms 双保险（配置层已按 0.1s 下限回退，此处防御硬钳制）
        self._interval_ms = max(100, int(float(interval) * 1000))
        self._cache = RemoteAutoCache(cache_size)
        self._has_windows = has_windows
        self._is_busy = is_busy
        self._display = display
        self._submit = submit
        self._notify = notify
        self._suppress_frame = suppress_frame
        self._get_windows_hidden = get_windows_hidden
        self._set_windows_hidden = set_windows_hidden
        self._hide_arm = hide_arm_before_capture
        self._capture_fn = capture_fn or _default_capture
        self._bbox_provider = bbox_provider or _default_bbox_provider
        self._timer_factory = timer_factory or _default_timer_factory
        # 持久化缓存回调（可选注入；None = 不接线，仅内存级命中）
        if persistent_lookup is not None and not callable(persistent_lookup):
            raise TypeError(
                "RemoteAutomationController 注入参数 persistent_lookup 必须可调用"
                f"或 None（收到 {type(persistent_lookup).__name__}）"
            )
        if persistent_put is not None and not callable(persistent_put):
            raise TypeError(
                "RemoteAutomationController 注入参数 persistent_put 必须可调用"
                f"或 None（收到 {type(persistent_put).__name__}）"
            )
        self._persistent_lookup = persistent_lookup
        self._persistent_put = persistent_put
        # 停顿（稳定观察）视觉提示回调（可选注入；None = 不接线）：进入观察
        # 传 True、退出观察传 False（宿主转发给触发器窗口 A 显示旋转图标）
        if settle_callback is not None and not callable(settle_callback):
            raise TypeError(
                "RemoteAutomationController 注入参数 settle_callback 必须可调用"
                f"或 None（收到 {type(settle_callback).__name__}）"
            )
        self._settle_callback = settle_callback
        # 稳定窗口帧数(构造注入,修改需重启):判变通过后连续 N 帧与候选
        # 哈希一致才提交,过滤打字机逐字输出的中间态;N=1 = 无稳定窗口
        self._settle_frames = max(1, int(settle_frames))
        # ---- 状态机 ----
        self._enabled = False  # 菜单开关「遥控器自动化: 关/开」
        self._running = False  # 自动状态：周期运行中（A 单击后进入）
        self._armed: object | None = None  # 当前装填目标（遥控截图控制器转发）
        self._baseline: Signature | None = None  # 基准精确哈希(首轮/命中/提交时更新)
        self._pending_change = False  # 截图变化状态（忙碌期间保持，恢复后提交）
        self._in_flight = False  # 本控制器提交的翻译在途中（宿主回执清除）
        self._pending_region: tuple[int, int] | None = None  # 在途请求的抓屏区域尺寸（回执写入缓存用）
        self._settle_pending = False  # 稳定观察中（判变通过后等待连续相似帧）
        self._settle_candidate: Signature | None = None  # 观察候选帧哈希(最后一张变化帧)
        self._settle_count = 0  # 已确认与候选相似的帧数（含进入帧）
        self._timer: object | None = None
        # ---- 实验观测（[hash-exp] 日志专用，不影响行为） ----
        self._exp_seq = 0  # 周期 tick 轮次计数（首轮/重启轮不计入）
        self._settle_refresh_streak = 0  # settle 候选连续刷新计数（像素噪声观测）

    # ---- 状态检视（QuickMenu 文案用） -------------------------------------------

    @property
    def enabled(self) -> bool:
        """菜单开关当前态（「遥控器自动化: 关/开」文案依据）。"""
        return self._enabled

    @property
    def remote_hidden(self) -> bool:
        """A/B 当前是否被用户隐藏（「隐藏遥控器/显示遥控器」文案依据）。"""
        return bool(self._get_windows_hidden())

    # ---- 菜单入口（QuickMenu 点击分发） -------------------------------------------

    def toggle_automation(self) -> None:
        """菜单「遥控器自动化」点击：开启/关闭自动化能力。"""
        self.set_enabled(not self._enabled)

    def set_enabled(self, enable: bool) -> None:
        """切换自动化开关（状态机 closed ↔ ready 的入口）。

        开启前提：A/B 已生成（快捷键模式开启中），否则经宿主提示并保持
        关闭（用户决议 A3）。开启只激活能力（装填期提示框压制等），不启动
        周期——等待 A 单击启动第一轮。关闭仅停止周期截图与变化判定等自动
        化能力，A/B 与遥控截图原有单击功能保留（需求）。
        """
        if enable == self._enabled:
            return
        if enable and not self._has_windows():
            self._notify(MSG_NEED_HOTKEY_MODE)
            logger.info("遥控器自动化开启失败：快捷键模式未开启（A/B 未生成）")
            return
        self._enabled = enable
        if enable:
            if self._armed is not None:
                # 开启时 B 已在装填中：同步压制该区域提示框（与装填事件同语义；
                # 回调第二参为 suppressed：True=压制隐藏 / False=解除显示）
                self._suppress_frame(self._armed, True)
            logger.info("遥控器自动化已开启（等待左键点击 A 窗口启动第一轮）")
            return
        self._stop_cycle()
        if self._armed is not None:  # 解除装填期的提示框压制（恢复显示）
            self._suppress_frame(self._armed, False)
        logger.info("遥控器自动化已关闭（保留遥控截图原有单击功能）")

    def toggle_remote_hidden(self) -> None:
        """菜单「隐藏遥控器/显示遥控器」点击：切换 A/B 用户级显隐。

        自动化按文档字面继续运行（用户决议 A6）：隐藏导致的截图区域像素
        变化复用既有变化检测流程，不需额外处理。
        """
        hidden = not self.remote_hidden
        self._set_windows_hidden(hidden)
        logger.info("遥控器 A/B 已%s（自动化状态不受影响）", "隐藏" if hidden else "恢复显示")

    # ---- 装填变化（RemoteScreenshotController 转发） -------------------------------

    def on_armed_changed(self, window) -> None:
        """B 装填状态变化：离开/切换目标时停止自动；装填期压制该区域提示框。

        需求：B 离开截图区域或捕获新的截图区域时停止自动截图、重置截图
        变化状态，等候再次左键点击 A 开始第一轮。提示框隐藏/恢复仅在自动
        化开启期间生效（需求「开启时」限定）。
        """
        if window is self._armed:
            return
        previous = self._armed
        self._armed = window
        if self._running:
            logger.info("遥控器自动化：B 离开/切换截图区域，停止自动截图")
            self._stop_cycle()
        if self._enabled:
            if previous is not None:
                self._suppress_frame(previous, False)  # 离开：解除压制，恢复该区域提示框
            if window is not None:
                self._suppress_frame(window, True)  # 进入：压制，隐藏该区域提示框

    # ---- A 单击（RemoteScreenshotController 转发，自动化开启时接管） ----------------

    def on_trigger_clicked(self, window) -> None:
        """A 左键单击（自动化开启且已装填时由遥控截图控制器转发）。

        ready 态 → 启动第一轮并进入 auto；auto 态 → 重启一轮（重置基准并
        立即提交，周期继续，用户决议 A5）。
        """
        if not self._enabled or window is None:
            return
        self._armed = window
        self._start_round()

    def _start_round(self) -> None:
        """首轮/重启轮共用入口：立即截图一轮并进入自动。

        首轮先查缓存（未命中提交；settle_frames>1 时进入稳定观察后提交）；
        重启轮（auto 态再次单击 A，决议 A5）作为缓存错误命中的人工兜底：
        跳过两级缓存与稳定观察，强制发起一次 API 翻译。
        """
        capture = self._capture_current()
        if capture is None:
            return  # 抓屏失败/目标失效：不进入自动状态，等候再次点击
        image, current = capture
        self._baseline = current
        self._pending_change = False
        self._clear_settle()  # 首轮/重启轮都重置观察（重启轮强制翻译不进观察）
        if self._running:
            logger.info("遥控器自动化：重启一轮截图翻译（周期继续，跳过缓存强制翻译）")
            logger.info(
                "[hash-exp] round=restart skip_cache=1 api=force %s",
                self._exp_tag(image, current),
            )
            self._process_change(image, current, use_cache=False)
            return
        self._running = True
        self._ensure_timer().start()
        logger.info(
            "遥控器自动化：第一轮截图翻译已启动（周期 %d ms）", self._interval_ms
        )
        logger.info(
            "[hash-exp] round=first interval_ms=%d %s",
            self._interval_ms,
            self._exp_tag(image, current),
        )
        if self._begin_settle(current):
            return
        self._process_change(image, current)

    # ---- 周期 tick 与变化判定 -------------------------------------------------------

    def _ensure_timer(self) -> object:
        """惰性创建周期计时器（首次进入自动状态时；便于离线测试免建 QTimer）。"""
        if self._timer is None:
            self._timer = self._timer_factory(self._interval_ms, self._on_tick)
        return self._timer

    @staticmethod
    def _exp_tag(image: Image.Image, signature: Signature) -> str:
        """[hash-exp] 统一观测字段：哈希前缀 + 图像尺寸/模式（供事后统计）。"""
        return (
            f"hash={signature[:16]} size={image.size[0]}x{image.size[1]}"
            f" mode={image.mode}"
        )

    def _on_tick(self) -> None:
        """周期 tick（主线程）：忙碌保持变化状态；恢复后先查缓存再提交。

        稳定观察(settle_frames>1):判变通过不立即提交,连续 N 帧与候选
        哈希一致才提交(过滤打字机逐字输出的中间态);观察期以候选为参照推进
        计数(与基准无关),画面持续变化则刷新候选。
        """
        if not self._enabled or not self._running:
            self._stop_cycle()
            return
        if self._armed is None:
            logger.info("遥控器自动化：装填目标已不存在，停止自动截图")
            self._stop_cycle()
            return
        capture = self._capture_current()
        self._exp_seq += 1
        if capture is None:
            logger.info(
                "[hash-exp] tick seq=%d capture=failed(保持周期,下轮重试)", self._exp_seq
            )
            return  # 本轮抓屏失败：保持周期，下一 tick 重试
        image, current = capture
        tag = self._exp_tag(image, current)
        if self._is_busy():
            # 需求：API 阻塞期间保持截图变化状态，继续周期性截图，不再比较。
            # 本控制器自己提交的在途请求不置挂起（结果回执后正常与基准比较，
            # 避免每次翻译完成后多一次冗余的「恢复提交」）；稳定观察态冻结，
            # 恢复后重新观察（画面稳定与否以恢复后为准）
            if not self._in_flight:
                self._pending_change = True
                logger.info(
                    "[hash-exp] tick seq=%d busy=1 change_hold=1 api=hold %s",
                    self._exp_seq,
                    tag,
                )
            return
        if self._settle_pending:
            # 稳定观察优先于变化/无变化分支：观察计数以候选为参照推进，不受
            # 基准相似性干扰（打字机完成后 current 仍远离基准，但与候选相似）
            self._advance_settle(image, current)
            return
        if self._pending_change:
            # 线路通畅后的第一 tick：把新的截图走变化路径（先查缓存，决议 A7）
            logger.info(
                "[hash-exp] tick seq=%d recover_change=1 api=retry %s", self._exp_seq, tag
            )
            if self._begin_settle(current):
                return
            self._process_change(image, current)
            return
        if self._baseline is None:
            logger.info(
                "[hash-exp] tick seq=%d baseline=none api=first %s", self._exp_seq, tag
            )
            if self._begin_settle(current):
                return
            self._process_change(image, current)
            return
        if current != self._baseline:
            logger.info(
                "[hash-exp] tick seq=%d change=y baseline=%s... %s",
                self._exp_seq,
                self._baseline[:16],
                tag,
            )
            if self._begin_settle(current):
                return
            self._process_change(image, current)
            return
        # 无变化(基准不随无变化的 tick 前移;精确哈希下仅像素完全一致判同,
        # 任何噪点/动画都算变化——实验核心观测点,原感知签名为 debug 静默);
        # 实验期升级 INFO:每 tick 均留痕,便于统计判变频率与哈希复现
        logger.info(
            "[hash-exp] tick seq=%d change=n api=none %s", self._exp_seq, tag
        )

    # ---- 稳定观察（settle_frames>1；过滤打字机逐字输出中间态） ----------------------

    def _begin_settle(self, current: Signature) -> bool:
        """画面变化后进入稳定观察（settle_frames>1）；返回 True=已拦截调用方。

        进入帧计为第 1 帧;后续每 tick 与候选哈希一致则计数推进、不一致(打字机
        继续输出或像素级噪声)则刷新候选归 1——中间态永不提交、永不写入缓存。进入时
        经 settle_callback 通知宿主(触发器 A 显示停顿旋转图标)。
        """
        if self._settle_frames <= 1:
            return False
        self._settle_pending = True
        self._settle_candidate = current
        self._settle_count = 1
        self._settle_refresh_streak = 0
        if self._settle_callback is not None:
            self._settle_callback(True)
        logger.info(
            "[hash-exp] settle enter(1/%d) hash=%s...",
            self._settle_frames,
            current[:16],
        )
        return True

    def _advance_settle(self, image: Image.Image, current: Signature) -> None:
        """稳定观察推进（观察态存在时的每个 tick）：以候选为参照。

        与候选哈希一致 → 计数推进,达 settle_frames 帧走变化路径(查缓存→
        提交);不一致(打字机继续输出或像素级噪声/动画)→ 刷新候选归 1,
        永不提交中间态。
        """
        if current == self._settle_candidate:
            self._settle_count += 1
            self._settle_refresh_streak = 0
            if self._settle_count < self._settle_frames:
                logger.info(
                    "[hash-exp] tick seq=%d settle=%d/%d match=1 api=hold %s",
                    self._exp_seq,
                    self._settle_count,
                    self._settle_frames,
                    self._exp_tag(image, current),
                )
                return
            logger.info(
                "[hash-exp] tick seq=%d settle=%d/%d stable=1 api=next %s",
                self._exp_seq,
                self._settle_count,
                self._settle_frames,
                self._exp_tag(image, current),
            )
            self._clear_settle()
            self._process_change(image, current)
            return
        self._settle_candidate = current
        self._settle_count = 1
        self._settle_refresh_streak += 1
        if self._settle_refresh_streak == 10:
            logger.warning(
                "[hash-exp] settle 候选已连续刷新 %d 次：疑似像素级噪声/动态背景"
                "导致永不稳定（画面静止后仍每帧不同；单击 A 可强制翻译）",
                self._settle_refresh_streak,
            )
        logger.info(
            "[hash-exp] tick seq=%d settle=refresh streak=%d api=hold %s",
            self._exp_seq,
            self._settle_refresh_streak,
            self._exp_tag(image, current),
        )

    def _clear_settle(self) -> None:
        """清除稳定观察状态（提交/取消/停止周期共用）。

        此前确在观察中时经 settle_callback 通知宿主（触发器 A 停转并复位
        图标角度）；未在观察中时静默（幂等，不产生冗余通知）。
        """
        was_pending = self._settle_pending
        self._settle_pending = False
        self._settle_candidate = None
        self._settle_count = 0
        self._settle_refresh_streak = 0
        if was_pending and self._settle_callback is not None:
            self._settle_callback(False)

    def _process_change(
        self, image: Image.Image, current: Signature, *, use_cache: bool = True
    ) -> None:
        """「画面已变化」的统一路径（首轮/常规变化/恢复分支共用）：

        use_cache=True（默认）先查缓存（决议 A7：命中直接上屏不发 API）；
        use_cache=False 用于重启轮人工兜底（决议 A5 的自然延伸：auto 态
        再次单击 A = 用户判定缓存命中错误，跳过两级缓存与回填强制翻译）。
        未命中且宿主空闲则提交 API（成功进入请求流程即重置变化状态，需求）；
        宿主恰好在途则保持变化状态等待恢复分支重试（同时只允许一个在途）。
        """
        self._baseline = current
        self._pending_change = False
        hit = None
        tag = self._exp_tag(image, current)
        if not use_cache:
            # 重启轮人工兑底（决议 A5）：跳过两级缓存强制翻译
            logger.info(
                "[hash-exp] decide round=restart mem_cache=skip db_cache=skip api=force %s",
                tag,
            )
        else:
            hit = self._cache.lookup(current)
            if hit is not None:
                logger.info("[hash-exp] decide mem_cache=hit db_cache=skip api=none %s", tag)
            elif self._persistent_lookup is not None:
                # 持久化二级命中（异常由存储层吞噬，None = 未命中）：命中直接上屏
                # 并回填内存（同会话同画面再次出现走零 IO 路径）；不入历史库，
                # 与内存命中语义一致（零写库：仅存储层内部刷 LRU 活性时间戳）
                hit = self._persistent_lookup(current)
                if hit is not None:
                    self._cache.put(current, hit)
                    logger.info("遥控器自动化：持久化缓存命中，直接上屏（不发 API、不入历史）")
                    logger.info(
                        "[hash-exp] decide mem_cache=miss db_cache=hit api=none %s", tag
                    )
                else:
                    logger.info(
                        "[hash-exp] decide mem_cache=miss db_cache=miss api=next %s", tag
                    )
            else:
                logger.info(
                    "[hash-exp] decide mem_cache=miss db_cache=off api=next %s", tag
                )
        if hit is not None:
            logger.info("遥控器自动化：缓存命中，直接上屏（不发 API）")
            self._display(hit)
            return
        if self._is_busy():
            self._pending_change = True
            logger.info("遥控器自动化：宿主在途，保持截图变化状态等待恢复")
            logger.info("[hash-exp] decide api=pending(host busy) %s", tag)
            return
        self._submit_capture(image, current)

    def _submit_capture(self, image: Image.Image, current: Signature) -> None:
        """提交翻译：宿主受理后标记在途（回执清除）；被拒则挂起变化状态。

        受理成功时记录抓屏区域尺寸（回执成功后随签名一并写入持久化缓存；
        仅诊断列，不参与命中判定）。
        """
        if self._submit(self._armed, image, current):
            self._in_flight = True
            self._pending_region = (int(image.size[0]), int(image.size[1]))
            logger.info("遥控器自动化：截图已提交翻译（签名 %d 格）", len(current))
            logger.info(
                "[hash-exp] api=submitted %s", self._exp_tag(image, current)
            )
        else:
            self._pending_region = None
            self._pending_change = True
            logger.info("遥控器自动化：宿主忙碌拒绝提交，保持变化状态等待恢复")
            logger.info(
                "[hash-exp] api=rejected(host busy) %s", self._exp_tag(image, current)
            )

    def _capture_current(self) -> tuple[Image.Image, Signature] | None:
        """抓取当前装填目标区域并计算像素精确哈希；失败/目标失效返回 None。

        装填目标区域不可用（窗口销毁竞态）时安全停止周期（需求：目标失效
        → 停止自动）；普通抓屏失败（锁屏等）保持周期，下一 tick 重试。

        抓屏前先经注入回调隐藏瞄准器 B（修订 A4 决议：手动拖动 B 引起的
        画面变化会污染判变与缓存命中判定；仅隐藏 B，触发器 A 保持
        可见；首轮与周期路径共用本入口，隐藏后不自动恢复——防反复隐藏/
        显示的爆闪，须用户「显示遥控器」手动恢复）。
        """
        if self._hide_arm is not None:
            self._hide_arm()
        try:
            bbox = self._bbox_provider(self._armed)
        except Exception:  # pragma: no cover - 窗口销毁竞态（真实路径）
            logger.info("遥控器自动化：装填目标区域不可用（窗口可能已销毁），停止自动截图")
            self._stop_cycle()
            return None
        try:
            image = self._capture_fn(bbox)
        except Exception as exc:
            logger.warning("遥控器自动化周期截图失败：%s", exc)
            return None
        return image, exact_signature(image)

    def _stop_cycle(self) -> None:
        """停止周期截图（回到等待点击态）：清变化状态、稳定观察与基准签名。"""
        self._running = False
        self._pending_change = False
        self._clear_settle()
        self._baseline = None
        if self._timer is not None:
            self._timer.stop()

    # ---- 宿主回执与生命周期 ---------------------------------------------------------

    def on_translation_result(
        self,
        signature: Signature | None,
        text: str | None,
        screenshot_id: int | None = None,
    ) -> None:
        """宿主回传自动化翻译结果（主线程）：成功回填缓存，并清除在途标记。

        中止/失败传 ``text=None``：不污染缓存；在途标记无论成败都必须清除，
        否则忙碌分支会永久跳过变化判定（自动化停在「在途」态）。

        成功且持久化写入回调已注入时,同步写入数据库缓存(空译文由存储
        层准入拒绝;``screenshot_id`` 为宿主落库 game_screenshot 的溯源 id,
        可为 None；写入失败由存储层降级记日志，不影响上屏与内存缓存）。
        """
        self._in_flight = False
        region = self._pending_region
        self._pending_region = None
        if text and signature is not None:
            self._cache.put(signature, text)
            if self._persistent_put is not None:
                width, height = region if region else (None, None)
                self._persistent_put(signature, str(text), width, height, screenshot_id)
                logger.info(
                    "[hash-exp] result ok text_len=%d cache_put=memory+db hash=%s...",
                    len(text),
                    str(signature)[:16],
                )
            else:
                logger.info(
                    "[hash-exp] result ok text_len=%d cache_put=memory hash=%s...",
                    len(text),
                    str(signature)[:16],
                )
        else:
            logger.info("[hash-exp] result failed/aborted cache_put=none(不污染缓存)")

    def on_hotkey_mode_changed(self, enabled: bool) -> None:
        """快捷键模式开/关（经 RemoteScreenshotController 转发）。

        退出模式即 A/B 销毁：自动化复位为「关」（用户决议 A3），周期与
        全部状态清空；模式开启无需处理（装填状态经 :meth:`on_armed_changed`
        送达）。
        """
        if enabled:
            return
        if self._enabled or self._running:
            logger.info("快捷键模式退出：遥控器自动化复位为关")
        self._armed = None
        self._enabled = False
        self._stop_cycle()

    def shutdown(self) -> None:
        """宿主退出时调用：停周期并复位（幂等）。"""
        self.on_hotkey_mode_changed(False)
