"""流式悬浮窗的核心 Mixin：装配、生命周期、队列消费与显示出口。

宿主依赖：本模块定义唯一的 ``__init__``（全部共享状态的初始化点），
其余 Mixin 经 ``self`` 访问这些状态；``_drain`` 是唯一跨线程汇聚点
（``queue.Queue`` + 80ms QTimer 主线程消费），其 23 个 ``elif`` 分支
原样保留，各 ``_handle_xxx`` 方法分散在各链路 Mixin 中。
"""

from __future__ import annotations

import logging
import math
import queue
import threading
import time

from PyQt6.QtCore import QRect, QTimer
from PyQt6.QtWidgets import QApplication

from .. import config, layout, translation_store, win32api
from ..quick_menu import QuickMenu
from ..quick_menu_anchor import (
    CLICK_SUPPRESS_SECONDS,
    AnchorContextMenu,
    QuickMenuAnchorWindow,
    default_anchor_position,
    is_anchor_reclick,
    menu_popup_position,
)
from ..restart import spawn_self
from ..screenshot import (
    AIChatWindow,
    ChatHistoryWindow,
    HotkeyMode,
    MouseLockController,
    RemoteAutomationController,
    RemoteScreenshotController,
    ScreenshotHistoryWindow,
    open_chat_store,
    open_store,
    signature_scheme_for_algo,
)
from ..screenshot.vision import screenshot_profile_id
from ..song_recognition import SongHistoryWindow
from ..song_recognition.store import open_store as open_song_store
from ..translation_cache import (
    TranslationCache,
    choice_translation_text,
    make_hash_func,
    translation_profile_id,
)
from ..translation_history_window import TranslationHistoryWindow
from ..translator import DEFAULT_SYSTEM_PROMPT
from ..tray_icon import ManagedItem, TrayIconController
from ..video import (
    AsrRtController,
    VideoRecorder,
    open_asr_store,
    resolve_asr_rt_options,
)
from .api_lanes import (
    DOMAIN_ASR_RT,
    DOMAIN_CLIP,
    DOMAIN_REMOTE_AUTO,
    DOMAIN_SCREENSHOT,
    DOMAIN_SCREENSHOT_BATCH,
    DOMAIN_SONG,
    DOMAIN_TRANSLATE,
    ApiLaneRegistry,
    LaneTicket,
)
from .choice_log import ChoiceEffectLog
from .constants import (
    CLICK_DELAY_MS,
    DRAIN_INTERVAL_MS,
    FOLLOW_INTERVAL_MS,
    RECORD_TICK_INTERVAL_MS,
)
from .display_queue import DisplayFrame, DisplayQueue
from .geometry import DOCK_CHOICES
from .visual import TITLE_GLOW_FACTOR
from .windows_style2 import resolve_window_classes

logger = logging.getLogger("renpy_overlay.stream_window")


class StreamOverlayCore:
    """流式悬浮窗门面核心：管理标题 + 正文双窗口，暴露队列化的对外接口。"""

    def __init__(
        self,
        target_pid: int,
        dock: str = "top-center",
        width: int = config.DEFAULT_STREAM_WINDOW_WIDTH,  # 正文窗尺寸来自 config.json
        height: int = config.DEFAULT_STREAM_WINDOW_HEIGHT,
        app_config: config.AppConfig | None = None,
        game_dir: str = "",
        skip_injection: bool = False,
        # 重启实参（设置窗口自动重启用）：cli 层组装（--pid / --data-dir），
        # 宿主只透传给 restart.spawn_self；缺省时回退自组 --pid
        restart_args: list[str] | None = None,
        on_quit=None,
    ):
        self.target_pid = target_pid
        # 跳过注入模式（需求 future_跳过注入.txt）：无游戏进程可定位/无文本捕获，
        # 以主屏为虚拟游戏窗口置顶摆放；单击/自动翻译不可用（入口禁用）
        self.skip_injection = bool(skip_injection)
        self._restart_args = list(restart_args) if restart_args else None
        self.dock = dock if dock in DOCK_CHOICES else "top-center"
        self.width = width
        self.height = height
        self.on_quit = on_quit
        self._config = app_config or config.AppConfig()
        self._title_gap = max(0, self._config.stream_window_title_gap)
        # 前台 API 并发（feat/api-concurrency）：域级在途计数替代全局互斥槽；
        # 仅 remote_auto 允许多在途，其余域默认单飞（局部锁，不阻塞其他域）。
        screenshot_concurrency = max(1, int(self._config.screenshot_api_concurrency))
        self._lanes = ApiLaneRegistry(
            capacities={DOMAIN_REMOTE_AUTO: screenshot_concurrency},
            # 防失控总上限：正常配置下不会触发（各域容量之和 < 该值）
            global_limit=max(12, 2 * screenshot_concurrency + 8),
        )
        self._lane_stops: dict[LaneTicket, threading.Event] = {}
        self._clip_ticket: LaneTicket | None = None  # 剪辑域槽（跨线程 acquire/release）
        self._asr_rt_ticket: LaneTicket | None = None  # 实时识别会话域槽
        # 正文窗上屏仲裁：并发结果按域合并、有序、停留可读后上屏
        self._display_queue = DisplayQueue(self._config.display_hold_seconds)
        self._content_epoch = 0  # 游戏内容（say/choice）世代号：作废旧 API 显示
        self._capture_in_progress = False  # 抓屏时序锁（隐藏-抓屏-恢复期间）

        # QApplication 必须先于任何 QWidget；进程此前可能已创建（复用之）
        self._app = QApplication.instance() or QApplication([])
        # 程序退出只由宿主 on_quit（快捷菜单/控制台 q/游戏退出）驱动：悬浮窗
        # 各窗均为 Tool（不计入 lastWindowClosed），而历史/弹窗等常规窗口是
        # 最后一个可见窗口时，默认 quitOnLastWindowClosed 会连带退出整个工具
        # （实测：预构建弹窗点 X 后程序整体退出）
        self._app.setQuitOnLastWindowClosed(False)
        # 窗口样式经配置切换（translate_window_style：1=既有透明双窗；
        # 2=半透明黑色新样式）；两类构造签名与属性面完全兼容，后续
        # 装配/跟随/交互/显示出口均不感知样式差异
        title_cls, body_cls = resolve_window_classes(self._config.translate_window_style)
        self._body_window = body_cls(
            self._config.stream_window_font_size,
            self._config.stream_window_line_spacing,
            host=self,
            fill_color=self._config.body_fill_color,
        )
        self._title_window = title_cls(
            self._config.stream_window_title_font_size,
            host=self,
            fill_color=self._config.body_fill_color,
        )
        self._body_window.resize(width, height)
        self._title_window.resize(width, 10)  # 真实高度随字体计算后由跟随循环设定
        self._body_window.move(100, 100)
        self._title_window.move(100, 100)

        # 标题窗物理高度：字体盒 + 上下余量（TITLE_GLOW_FACTOR，保持既有几何
        # 外观），按窗口 DPR 从逻辑像素换算
        title_h_logical = self._title_window.fm.height() + TITLE_GLOW_FACTOR * (
            self._config.stream_window_title_font_size
        )
        self._title_h = max(12, int(math.ceil(title_h_logical * self._body_window.dpr())))
        self._title_window.resize(width, self._title_h)

        self._body_hwnd = self._body_window.hwnd
        self._title_hwnd = self._title_window.hwnd
        # 注入相关入口（预构建翻译缓存）内嵌在标题窗文本右侧，注入确认后经
        # _handle_injected 注入；预构建主窗口单例（惰性创建，关闭即清引用）
        self._game_dir = game_dir or ""
        self._injected = False
        self._prebuild_window = None
        self._settings_window = None
        logger.debug(
            "流式悬浮窗 HWND：正文=0x%X 标题=0x%X（标题高=%dpx 间距=%dpx）",
            self._body_hwnd,
            self._title_hwnd,
            self._title_h,
            self._title_gap,
        )

        self._queue: queue.Queue = queue.Queue()
        self._closed = False
        self._target_hwnd = 0
        self._visible = False  # 首次定位成功后才显示，避免旧位置闪烁
        self._locked = False
        self._dragging = False
        self._resizing = False  # 八向拉伸进行中（未锁定；拉伸期间跟随短路）
        self._resize_edge: str | None = None
        self._drag_last = (0, 0)  # 拉伸增量基准（上一帧鼠标物理坐标）
        self._resize_min = (0.0, 0.0)  # 拉伸最小尺寸（物理像素，按下时计算）
        self._resize_hover_state = None  # 悬停观测去重键（窗口角色 + 命中边）
        self._resize_debug_last = 0.0  # 拉伸观测 DEBUG 的上次输出时刻（节流）
        self._drag_grab = (0, 0)
        self._drag_size = (width, height)
        self._drag_origin = (0, 0)
        self._user_offset: tuple[int, int] | None = None
        self._layout_pending_position = False  # layout 恢复的一次性定位（follow 首个 tick 消费）
        self._last_topmost_log = 0.0
        self._last_minimize_log = 0.0  # 最小化隐藏节流日志（follow.py）
        self._press_pos: tuple[int, int] | None = None
        self._click_suppress_until = 0.0
        self._title_text = ""
        self._last_say: dict | None = None
        self._translating = False
        # 听歌识曲：与翻译互斥的进行中标志；stop 让录制/识别尽快结束
        self._recognizing = False
        self._song_stop: threading.Event | None = None
        self._record_deadline = 0.0
        self._translation_seq = 0
        self._stream_seq = 0  # 正文窗正在流式呈现的翻译世代号（0 = 非翻译内容）
        # 提示词 profile：默认提示词 → 空串（哈希与历史完全一致，旧缓存继续命中）
        self._translation_profile = translation_profile_id(
            self._config.system_prompt, DEFAULT_SYSTEM_PROMPT
        )
        self._profile_hash = make_hash_func(self._translation_profile)
        self._screenshot_profile = screenshot_profile_id(
            self._config.screenshot_prompt, self._config.screenshot_retry_prompt
        )
        self._translation_cache = TranslationCache(
            max_bytes=self._config.translation_cache_size_kb * 1024,
            hash_func=self._profile_hash,
        )
        self._translation_store = translation_store.open_store(
            game_dir or None, hash_func=self._profile_hash
        )
        # 截图翻译：独立数据库 + 快捷菜单（窗口池），历史窗口单例惰性创建
        self._screenshot_store = open_store(game_dir or None)
        if self._screenshot_store is not None:
            # 首次运行只记录不清空；profile 不一致才重建签名缓存
            self._screenshot_store.ensure_signature_profile(self._screenshot_profile)
        # 听歌识曲：成功识别结果独立落库（game_song.db，与 screenshot.db 同目录）
        self._song_store = open_song_store(game_dir or None)
        # AI 对话：用户消息与回复成对落库（chat.db，与 screenshot.db 同目录）
        self._chat_store = open_chat_store(game_dir or None)
        # 语音识别：成功识别的音频片段与文本落库（asr.db，与其它库同目录）
        self._asr_store = open_asr_store(game_dir or None)
        # 选项副作用日志：纯逻辑累积（choice 事件旁路，独立于正文窗与翻译
        # 链路）；弹窗视图由标题窗入口图标按需开合，关闭即清空累积
        self._choice_log = ChoiceEffectLog()
        self._choice_log_window = None
        # AI 对话（OCR/发送）与翻译/识曲共用「同时只允许一个 API 调用」互斥：
        # 对话侧经 _acquire/_release_chat_slot 占用，三个既有入口同样检查它
        self._chat_busy = False
        self._chat_ticket: LaneTicket | None = None  # 对话域槽（发送/OCR 共用）
        self._chat_window: AIChatWindow | None = None
        self._quick_menu = QuickMenu(
            on_capture_click=self.request_screenshot_translation,
            on_open_history=self._open_history,
            on_recognize_song=self.request_song_recognition,
            on_open_song_history=self._open_song_history,
            on_open_chat=self._open_chat,
            on_open_chat_history=self._open_chat_history,
            on_open_translation_history=self._open_translation_history,
            on_quit=self.request_close,
            on_record_video=self._toggle_video_record,
            on_open_video_clip=self._open_video_clip,
            on_open_asr_history=self._open_asr_history,
            on_open_prebuild=self.request_prebuild,
            on_open_settings=self._open_settings,
        )
        # 快捷键模式：全局热键主开关 + 8 窗口键，联动控制模块的布局锁定；
        # 提示走标题窗唯一出口，触发翻译直接复用截图翻译入口（含既有提示规则）
        self._hotkey_mode = HotkeyMode(
            controller=self._quick_menu,
            notify=self._update_title,
            trigger_translation=self.request_screenshot_translation,
            main_hotkey=self._config.hotkey_main,
            window_hotkeys=self._config.hotkey_windows,
        )
        self._quick_menu.attach_hotkey_mode(self._hotkey_mode)
        # 遥控截图：快捷键模式期间存在的 A/B 触发/瞄准小圆窗（与主开关相互
        # 独立）；A 单击经装填状态批量复用截图翻译入口（含在途互斥与提示，
        # len==1 与原单窗口入口逐行为一致）；remote_screenshot_hide 注入为
        # 「隐藏遥控器」用户级显隐初值（true 时生成后保持隐藏，自动化与
        # 快捷菜单文案经 user_hidden 回调同步感知）
        self._remote_screenshot = RemoteScreenshotController(
            enable=self._config.remote_screenshot_enable,
            diameter_a=self._config.remote_screenshot_diameter_a,
            diameter_b=self._config.remote_screenshot_diameter_b,
            locked_windows_provider=self._quick_menu.locked_windows,
            trigger=self.request_screenshot_translation_batch,
            user_hidden=self._config.remote_screenshot_hide,
            # 瞄准器数量(remote_screenshot_aimer_count,默认 1):构造期注入,
            # 每个瞄准器须装填不同截图区域(同区域先到先得);修改需重启生效
            aimer_count=self._config.remote_screenshot_aimer_count,
        )
        self._hotkey_mode.attach_remote_screenshot(self._remote_screenshot)
        # 遥控器自动化：周期截图 + 感知哈希变化检测 + 缓存命中（装填状态复用
        # 遥控截图控制器）；提交走视觉链路但不隐藏窗口；API 成功落库
        # screenshot.db 并回填持久化缓存，缓存命中（内存/数据库）零写库
        self._remote_automation = RemoteAutomationController(
            interval=self._config.remote_screenshot_interval,
            cache_size=self._config.remote_cache_size_count,
            # 画面签名算法(remote_signature_algo,1=精确哈希默认/2=感知签名):
            # 启动时读取一次并构造期注入,运行中修改需重启生效(非法值在
            # config 层与 scheme 工厂双重校验,降级回退精确哈希并记 WARNING)
            scheme=signature_scheme_for_algo(self._config.remote_signature_algo),
            has_windows=lambda: self._remote_screenshot.windows_created,
            is_busy=self._is_remote_auto_busy,
            display=self._display_remote_auto_text,
            submit=self._submit_remote_auto_translation,
            notify=self._update_title,
            suppress_frame=self._quick_menu.set_frame_suppressed,
            get_windows_hidden=lambda: self._remote_screenshot.user_hidden,
            set_windows_hidden=self._remote_screenshot.set_user_hidden,
            persistent_lookup=self._lookup_persistent_cache,
            persistent_put=self._put_persistent_cache,
            # 修订 A4 决议：每轮抓屏前隐藏瞄准器 B（仅 B，A 保持可见作缓存
            # 错误命中时的手动兜底）——手动拖动 B 的画面变化会污染感知
            # 签名与缓存命中；隐藏后不自动恢复（防反复隐藏/显示的爆闪），
            # 须用户「显示遥控器」手动恢复
            hide_arm_before_capture=self._remote_screenshot.hide_arm_window,
            settle_frames=self._config.remote_settle_frames,
            settle_callback=self._remote_screenshot.set_trigger_settle,
            # 多瞄准器 wave 汇总上屏（首个结果清屏、后续追加带色块新行）；
            # 单装填不触发本回调（控制器单值机制路径零变化）
            display_batch=self._display_remote_auto_batch,
        )
        self._remote_screenshot.attach_automation(self._remote_automation)
        self._quick_menu.attach_remote_automation(self._remote_automation)
        # 锁鼠标区域：ClipCursor 限制 + 逃脱全局热键（保底退出）；窗口由
        # 控制器自持，不进截图窗口池，与布局锁定三组接口互不影响
        self._mouse_lock = MouseLockController(
            notify=self._update_title,
            escape_hotkey=self._config.hotkey_mouse_escape,
        )
        self._quick_menu.attach_mouse_lock(self._mouse_lock)
        # 视频录制：ffmpeg gdigrab + 环回录音双流（自备 ffmpeg，缺失时降级提示）；
        # 菜单「录制视频」开关式入口，提示走标题窗唯一出口
        self._video_recorder = VideoRecorder(
            notify=self._update_title,
            game_dir=game_dir,
        )
        self._quick_menu.attach_recorder(self._video_recorder)
        # 实时语音识别：开关式后台功能（AsrRtController 自持状态）；开启占用
        # 对话互斥槽阻塞其余 API 请求（is_busy 合并预构建在途，P5 决议），
        # 识别事件经队列回主线程上屏，实时结果不入 asr.db（需求）
        self._asr_rt = AsrRtController(
            submit=lambda kind, payload: self._queue.put((kind, payload)),
            notify=self._update_title,
            is_busy=lambda: (
                self._is_any_api_busy()
                or (self._prebuild_window is not None and self._prebuild_window.is_running)
            ),
            acquire=self._acquire_chat_slot,
            release=self._release_chat_slot,
            options=lambda: resolve_asr_rt_options(self._config),
            on_state=self._on_asr_rt_state,
        )
        self._quick_menu.attach_asr_rt(self._asr_rt)
        # 快捷菜单锚点（需求 future_右键快捷菜单_分离）：独立圆形半透明窗口
        # 承载快捷菜单开关入口（标题/正文窗不再响应右键）；默认位置取主屏
        # 可用区域中心（首次运行无 layout 记录时），直径取 config 初始默认值
        screen = QApplication.primaryScreen()
        anchor_pos = None
        if screen is not None:
            pos = default_anchor_position(
                screen.availableGeometry(), self._config.quick_menu_anchor_diameter
            )
            anchor_pos = (pos.x(), pos.y())
        self._menu_anchor = QuickMenuAnchorWindow(
            diameter=self._config.quick_menu_anchor_diameter,
            on_toggle_menu=self._open_menu_from_anchor,
            initial_pos=anchor_pos,
        )
        self._menu_anchor.show()
        # 实时识别显示状态：已定稿句列表 + 当前句全文（同参考实现，
        # 每次事件全量重算显示文本后差分上屏）
        self._asr_rt_finals: list[str] = []
        self._asr_rt_current = ""
        self._history_window: ScreenshotHistoryWindow | None = None
        self._song_history_window: SongHistoryWindow | None = None
        self._asr_history_window = None  # 语音识别历史窗口单例（惰性创建）
        self._video_clip_window = None  # 视频剪辑窗口单例（关闭即销毁，destroyed 清引用）
        self._chat_history_window: ChatHistoryWindow | None = None
        self._translation_history_window: TranslationHistoryWindow | None = None
        self._screenshot_suppress = False  # 截图瞬间抑制跟随循环重新显示
        self._context_menu_open = False  # 快捷菜单打开期间暂停周期性置顶重申
        self._last_translation_input: str | None = None
        self._last_cache_hit_original: str | None = None  # 最近缓存命中原文（定位入口用）
        self._lock_started_at = 0.0
        self._auto_skip_reason: str | None = None
        # Menu 合并译文呈现（show_original_text=false）：提问译文与选项译文
        # 整合为一段整替上屏。提问经独立通道解析（两级缓存优先，未命中独立
        # 线程，独立世代号作废迟到结果）；选项译文目标（编号拼接，兼作缓存
        # 键）与既有翻译链路完全不变（见 translate_flow._present_menu_translation）
        self._menu_prompt_pending_input: str | None = None  # choice 登记的提问原文
        self._menu_prompt_input: str | None = None  # 已进入合并流程（""=无提问菜单）
        self._menu_prompt_state: str = "idle"  # idle / pending / ready / failed
        self._menu_prompt_translated: str | None = None  # 提问译文
        self._menu_prompt_seq: int = 0  # 世代号：作废在途线程的迟到结果
        self._menu_prompt_stop: threading.Event | None = None
        self._menu_choice_translated: str | None = None  # 已就绪待合并的选项译文
        # 运行时翻译模式（仅内存状态）：初值取自 config.json 的 auto_translate，
        # 标题窗「切换翻译模式」入口可随时切换，不回写配置文件
        self._auto_translate_on = self._config.auto_translate

        self._drain_timer = QTimer()
        self._drain_timer.setInterval(DRAIN_INTERVAL_MS)
        self._drain_timer.timeout.connect(self._drain)
        self._follow_timer = QTimer()
        self._follow_timer.setInterval(FOLLOW_INTERVAL_MS)
        self._follow_timer.timeout.connect(self._follow)
        self._click_timer = QTimer()
        self._click_timer.setSingleShot(True)
        self._click_timer.setInterval(CLICK_DELAY_MS)
        self._click_timer.timeout.connect(self._on_delayed_click)
        self._auto_timer = QTimer()
        self._auto_timer.timeout.connect(self._auto_translate_tick)
        self._record_timer = QTimer()
        self._record_timer.setInterval(RECORD_TICK_INTERVAL_MS)
        self._record_timer.timeout.connect(self._record_tick)
        # 系统托盘（需求 future_托盘图标.txt）：全部悬浮窗一键隐藏/恢复的第二
        # 入口；退出复用 request_close（与快捷菜单同一函数引用，单一退出路径）；
        # 托盘不可用/构造失败时降级为无（hidden 恒 False），不影响主程序
        self._tray = TrayIconController(
            items_provider=self._tray_managed_items, on_quit=self.request_close
        )
        # 窗口布局持久化（需求 future_恢复布局.txt）：装配末尾一次性读取并
        # 恢复（此时 quick_menu/hotkey_mode/日志窗入口句柄已全部就绪，恢复
        # 顺序见 _apply_layout）；恢复期间的标题提示随后被启动文案覆盖
        self._load_and_apply_layout()
        self._update_title("正在启动…")

    # ------------------------------------------------------------ 对外接口

    def set_status(self, text: str) -> None:
        self._queue.put(("status", text))

    def push_say(self, who: str, what: str, source: str = "", ts: float | None = None) -> None:
        self._queue.put(("say", {"who": who, "what": what, "src": source, "ts": ts or time.time()}))

    def push_choice(
        self,
        items: list[str],
        who: str = "",
        what: str = "",
        effects: list | None = None,
    ) -> None:
        """分支选项出现（跨线程安全，经队列回主线程展示）。"""
        self._queue.put(
            ("choice", {"items": list(items), "who": who, "what": what, "effects": effects})
        )

    def push_choice_pick(self, index: int, caption: str) -> None:
        """玩家做出选择（跨线程安全，经队列回主线程展示）。"""
        self._queue.put(("choice_pick", {"index": index, "caption": caption}))

    def hint(self, text: str) -> None:
        self._queue.put(("hint", text))

    def toggle_visible(self) -> None:
        self._queue.put(("cmd", "toggle"))

    def reset_position(self) -> None:
        """恢复"自动停靠"（清除手动拖动锁定的位置）。"""
        self._queue.put(("cmd", "dock"))

    def request_close(self) -> None:
        self._queue.put(("cmd", "quit"))

    def _open_settings(self) -> None:
        """快捷菜单「设置」：打开/唤回设置窗口（单例，关闭即清引用）。"""
        if self._closed:
            return
        from ..settings_window import SettingsWindow  # 局部导入：仅入口时加载

        window = self._settings_window
        if window is not None:
            window.show()
            window.raise_()
            window.activateWindow()
            return
        self._settings_window = SettingsWindow(
            on_reload=self.reload_config,
            on_restart=self.request_restart,
            on_closed=lambda: setattr(self, "_settings_window", None),
        )
        self._settings_window.show()
        logger.info("设置窗口已打开")

    def _open_menu_from_anchor(self) -> None:
        """快捷菜单锚点单击：开合快捷菜单（菜单构建与分发全在 QuickMenu）。

        exec 阻塞期间置位 ``_context_menu_open``，暂停锁定态每 200ms 的
        周期性置顶重申 —— 否则流式窗会被 reassert 到 TOPMOST 层组顶部，
        反过来盖住刚弹出的菜单（与旧右键路径同一语义）。弹出位置由锚点
        按菜单实际尺寸自适应选边（menu_popup_position：紧贴锚点边缘、
        不覆盖锚点）。

        双击切换锁定：单击松开即弹菜单后，双击的第二击会作为“菜单外点击”
        关闭刚打开的菜单（模态 grab 下锚点收不到第二击与 DClick）。菜单用
        :class:`AnchorContextMenu` 记录该次按下的全局位置与时刻，再由
        :func:`is_anchor_reclick` 按“系统双击时间 + 位移容差”判定 —— 与
        Qt/系统原生双击同判据；Esc 或点屏幕别处关闭不会误判为第二击。
        菜单开合闪烁仍为已接受的取舍（换取锁定态单击零延迟）。

        exec 期间同时暂停锚点锁定态自动隐藏（``suspend_auto_hide``）：模态
        grab 下锚点收不到 leave/enter，且鼠标常停在菜单上（＝锚点外），
        不暂停会被判定为持续离开而误隐藏；关闭时按当前位置重算。
        """
        self._context_menu_open = True
        menu: AnchorContextMenu | None = None
        try:
            self._menu_anchor.suspend_auto_hide()
            anchor_rect = self._menu_anchor.geometry()

            def make_menu() -> AnchorContextMenu:
                nonlocal menu
                menu = AnchorContextMenu()
                return menu

            chosen = self._quick_menu.show_context_menu(
                anchor_rect.topLeft(),
                popup_positioner=lambda popup: menu_popup_position(
                    anchor_rect, popup.sizeHint(), self._anchor_screen_rect()
                ),
                menu_factory=make_menu,
            )
            if (
                chosen is None
                and menu is not None
                and is_anchor_reclick(
                    menu.dismiss_global,
                    menu.dismiss_monotonic,
                    self._menu_anchor.last_click_press_global,
                    self._menu_anchor.last_click_press_monotonic,
                    win32api.double_click_time_ms(),
                )
            ):
                # 菜单被锚点上的同位置第二击关闭：切换锁定态，并抑制双击
                # 余波/三击（避免第三击立刻把菜单重新打开）
                self._menu_anchor.toggle_lock()
                self._menu_anchor.suppress_clicks(CLICK_SUPPRESS_SECONDS)
        finally:
            self._context_menu_open = False
            self._menu_anchor.resume_auto_hide()  # 菜单关闭：按当前位置重算自动隐藏计时
            self._reassert_topmost()  # 菜单关闭后立即恢复各窗的置顶层级

    def _anchor_screen_rect(self) -> QRect:
        """锚点所在屏幕的可用区域（QRect，Qt 全局逻辑坐标；选边定位参照系）。"""
        screen = self._menu_anchor.window().screen()
        if screen is None:
            screen = QApplication.primaryScreen()
        if screen is None:  # pragma: no cover - 无显示环境兜底
            return QRect(0, 0, 1920, 1080)
        return screen.availableGeometry()

    def request_restart(self) -> str | None:
        """重启：分离拉起新实例，成功则经 on_quit 走既有退出链（设置窗口「重启」触发）。

        新实例由 restart.spawn_self 以相同形态（frozen/源码）启动，携带 cli 层
        组装的重启实参（注入模式 --pid、跳过注入模式 --data-dir），自行完成
        「读最新 config.json → 重新注入 → 新悬浮窗」；本实例经 on_quit 进入
        与普通退出同一汇聚点（卸载游戏端代理 → 停 IPC → 释放远程内存），
        绝不二次注入不卸载（agent.start 重复调用不会停止旧 sender 线程）。

        返回 None=已触发重启；错误字符串=拉起失败（调用方提示并保留当前会话）。
        """
        extra = self._restart_args or (["--pid", str(self.target_pid)] if self.target_pid else [])
        if not extra or not spawn_self(extra):
            return "启动新实例失败，详见日志"
        if callable(self.on_quit):
            try:
                self.on_quit()
            except Exception:  # pragma: no cover - 退出回调失败不影响重启结果
                logger.exception("重启退出回调失败")
        return None

    def reload_config(self) -> str | None:
        """重新加载 config.json 并热应用到运行时（设置窗口「确定」触发）。

        返回 None=成功；错误字符串=失败原因（设置窗口提示；已写盘的
        新配置不受影响，运行时整体回退旧配置）。热应用范围：

        - API 参数 / 截图压缩比 / 识曲时长等现取键：引用替换即生效；
        - 流式文字填充色（body_fill_color）：纯绘制参数，重绘即生效；
        - 自动翻译轮询间隔：重设定时器（开关是运行时状态，保留用户
          当前选择不覆盖，下次启动读新值）；
        - 全局热键组 / 锁鼠标逃脱键：重建控制器并重注册；

        无法热应用的键（双窗样式与尺寸、对话窗尺寸、fullscreen_mode、
        内存缓存容量、遥控截图参数）不做热切换（风险点：运行中单例持有
        字体/几何，双层控制器重建风险高）——设置窗口在重载成功后弹
        「是否重启载入配置？」二次确认，由用户决定是否重启统一载入。
        """
        try:
            new_cfg = config.load_config()
        except Exception as exc:  # 读取异常：运行时保持现状
            logger.warning("重载配置失败（读取）：%s", exc)
            return f"读取配置失败：{exc}"
        old_cfg = self._config
        self._config = new_cfg
        errors = self._apply_runtime_config(new_cfg)
        if errors:
            # 任一组件重建失败：整体回退旧配置（旧键已注销，用旧值重建即恢复）
            self._config = old_cfg
            fallback_errors = self._apply_runtime_config(old_cfg)
            if fallback_errors:
                logger.error("配置回退未完全成功：%s", "；".join(fallback_errors))
            message = "；".join(errors)
            logger.warning("配置热重载失败，已回退原配置：%s", message)
            return f"{message}（已回退原配置）"
        logger.info("配置已热重载并生效（重启问询由设置窗口二次确认弹窗承担）")
        return None

    def _apply_prompt_profiles(self, cfg: config.AppConfig) -> list[str]:
        """提示词 profile 变更 → 切换缓存哈希口径并清理旧语言缓存。

        - 翻译缓存/数据库：set_hash_func（内存清空，数据库保留旧条目共存）；
        - 遥控器自动化：内存缓存清空 + 签名缓存按 ``overlay_meta`` 指纹重建。
        默认提示词 profile 为空串，故未自定义时本方法恒为无操作。
        """
        errors: list[str] = []
        profile = translation_profile_id(cfg.system_prompt, DEFAULT_SYSTEM_PROMPT)
        if profile != self._translation_profile:
            self._translation_profile = profile
            self._profile_hash = make_hash_func(profile)
            self._translation_cache.set_hash_func(self._profile_hash)
            if self._translation_store is not None:
                self._translation_store.set_hash_func(self._profile_hash)
            logger.info(
                "翻译提示词 profile 已切换（%s），旧缓存键不再命中",
                profile or "default",
            )
        shot_profile = screenshot_profile_id(cfg.screenshot_prompt, cfg.screenshot_retry_prompt)
        if shot_profile != self._screenshot_profile:
            self._screenshot_profile = shot_profile
            try:
                self._remote_automation.clear_cache()
            except Exception as exc:  # pragma: no cover - 控制器已销毁竞态
                logger.warning("遥控器缓存清理失败：%s", exc)
                errors.append(f"遥控器缓存清理失败：{exc}")
            if self._screenshot_store is not None:
                try:
                    self._screenshot_store.ensure_signature_profile(shot_profile)
                except Exception as exc:  # pragma: no cover - 库降级已内部处理
                    logger.warning("截图签名缓存清理失败：%s", exc)
                    errors.append(f"截图签名缓存清理失败：{exc}")
        return errors

    def _apply_runtime_config(self, cfg: config.AppConfig) -> list[str]:
        """把 ``cfg`` 热应用到运行时组件（热键/鼠标锁重建 + 定时器间隔）。"""
        errors: list[str] = self._apply_prompt_profiles(cfg)
        try:
            self._body_window.set_fill_color(cfg.body_fill_color)
            self._title_window.set_fill_color(cfg.body_fill_color)
        except Exception as exc:  # pragma: no cover - 纯绘制参数异常极罕见
            errors.append(f"文字填充色应用失败：{exc}")
        try:
            self._auto_timer.setInterval(self._auto_interval_ms())
            if self._auto_translate_on:
                self._auto_timer.start()
        except Exception as exc:  # pragma: no cover - 定时器异常极罕见
            errors.append(f"自动翻译间隔应用失败：{exc}")
        try:
            # 热重载重建会丢失模式开关状态（实测缺陷 2026-11-14：设置窗口「确定」
            # 必经本路径，enabled 被重置为 False，退出链把 False 写进
            # layout.json，重启后快捷键模式丢失）。重建后恢复开启：set_enabled
            # 的全部联动均幂等（lock_layout 重复锁定无害、on_hotkey_mode_changed
            # 已生成即跳过、_register_all 自带防御清理），旧对象开启期的布局
            # 锁定也由此被新对象接管而非残留（否则热键已注销而布局仍锁，
            # 即便不重启快捷键也已静默失效）。
            hotkey_was_enabled = self._hotkey_mode.enabled
            self._hotkey_mode.shutdown()
            self._hotkey_mode = HotkeyMode(
                controller=self._quick_menu,
                notify=self._update_title,
                trigger_translation=self.request_screenshot_translation,
                main_hotkey=cfg.hotkey_main,
                window_hotkeys=cfg.hotkey_windows,
            )
            self._quick_menu.attach_hotkey_mode(self._hotkey_mode)
            self._hotkey_mode.attach_remote_screenshot(self._remote_screenshot)
            if hotkey_was_enabled:
                self._hotkey_mode.set_enabled(True)
        except Exception as exc:
            logger.exception("热键组重注册失败")
            errors.append(f"热键重注册失败：{exc}")
        try:
            self._mouse_lock.shutdown()
            self._mouse_lock = MouseLockController(
                notify=self._update_title,
                escape_hotkey=cfg.hotkey_mouse_escape,
            )
            self._quick_menu.attach_mouse_lock(self._mouse_lock)
        except Exception as exc:
            logger.exception("锁鼠标逃脱键重注册失败")
            errors.append(f"锁鼠标热键重注册失败：{exc}")
        # 剪辑窗口已打开时热替换配置引用：后续「制作字幕」/「一键字幕」取新值
        # （运行中的 worker 持有任务启动快照，不受影响；窗口无需重开/重启）
        clip_window = getattr(self, "_video_clip_window", None)
        if clip_window is not None:
            try:
                clip_window.update_config(cfg)
            except Exception as exc:  # pragma: no cover - 窗口销毁竞态
                errors.append(f"剪辑窗口配置更新失败：{exc}")
        # 预构建窗口同理：下次任务取新提示词与同 profile 哈希（运行中任务不受影响）
        prebuild_window = getattr(self, "_prebuild_window", None)
        if prebuild_window is not None:
            try:
                prebuild_window.update_config(cfg)
            except Exception as exc:  # pragma: no cover - 窗口销毁竞态
                errors.append(f"预构建窗口配置更新失败：{exc}")
        return errors

    # ------------------------------------------------------------ 布局持久化

    def _load_and_apply_layout(self) -> None:
        """启动时读取 layout.json 并恢复上次窗口状态（需求 future_恢复布局.txt）。

        无 game_dir（存储降级场景）或文件缺失/损坏/版本不支持时静默跳过，
        按默认布局启动；加载成功后按恢复顺序应用（顺序即正确性，见
        :meth:`_apply_layout`）。仅运行时覆盖，不回写 config.json（冲突时
        以 layout 优先）；设置窗口仍只改 config.json。恢复异常兜底：
        布局问题绝不阻塞启动（沿配置问题绝不导致崩溃的项目原则），失败
        按默认布局继续运行并留痕。
        """
        path = layout.layout_path_for(self._game_dir or None)
        if path is None:
            return
        state = layout.load_layout(path)
        if state is None:
            return
        logger.info("已读取布局文件：%s", path)
        try:
            self._apply_layout(state)
        except Exception:  # pragma: no cover - 运行环境竞态的残响不阻启动
            logger.exception("布局恢复失败，按默认布局启动")

    def _apply_layout(self, state: layout.LayoutState) -> None:
        """按恢复顺序应用布局（顺序即正确性；需求 future_恢复布局.txt）。

        1) 流式窗口：尺寸/锁定/偏移写回运行时并置一次性 pending 定位标志
           （follow 首个有效 tick 消费——锁定态的常规路径不移动窗口，恢复
           为锁定时必须在此定位，否则两窗停留构造期默认位置）；保存坐标
           落到当前虚拟桌面之外（分辨率/显示器变化）丢弃偏移回退自动停靠
           （尺寸保留）；
        2) 截图窗口：按创建序恢复（颜色随池序自动对齐），坐标离屏回退级联
           定位，计入上限（超限已在解析层截断）；
        3) 快捷键模式：必须在第 2 步之后开启——锁定窗口表在模式开启瞬间
           快照，顺序颠倒会记不到窗口；仅恢复模式开关（主开关恒为关）；
        4) 选项副作用日志窗口：跳过注入模式硬守卫——即便复制了别处的
           layout 文件也不显示（需求）；恢复位置/大小/锁定，不再从功能
           图标右上角弹出；
        5) 快捷菜单锚点：恢复直径/位置/锁定态（直径恢复优先于 config
           初始默认值）；坐标离屏回退默认位置；layout 无锚点记录（如旧版
           布局文件）时跳过恢复，保持启动初始位置。
        """
        stream = state.stream_window
        self.width = stream.width
        self.height = stream.height
        self._body_window.resize(self.width, self.height)
        self._title_window.resize(self.width, self._title_h)
        offset = stream.user_offset
        if offset is not None and stream.abs_rect is not None:
            left, top, right, bottom = stream.abs_rect
            if not layout.rect_intersects_any_screen(
                left,
                top,
                max(1, right - left),
                max(1, bottom - top),
                [win32api.virtual_screen_rect()],
            ):
                logger.warning("layout 记录的流式窗口坐标落到当前虚拟桌面之外，回退自动停靠")
                offset = None
        self._user_offset = offset
        if stream.locked:
            self._locked = True
            logger.info("布局恢复：流式窗口恢复为锁定态（与双击锁定同一状态位）")
        self._layout_pending_position = True
        self._restore_screenshot_windows(state.screenshot_windows)
        if state.hotkey_mode and not self._hotkey_mode.enabled:
            self._hotkey_mode.set_enabled(True)
        choice = state.choice_log_window
        choice_restored = False
        if choice.open and not self.skip_injection:
            self._open_choice_log(
                choice.width,
                choice.height,
                pos=(choice.x, choice.y),
                locked=choice.locked,
            )
            choice_restored = self._choice_log_window is not None
        elif choice.open and self.skip_injection:
            logger.info("跳过注入模式不恢复选项副作用日志窗口（需求：无此窗口）")
        anchor_state = state.quick_menu_anchor
        anchor_desc = "无记录（保持初始位置）"
        if anchor_state is not None:
            anchor_pos: tuple[int, int] | None = (anchor_state.x, anchor_state.y)
            if not layout.rect_intersects_any_screen(
                anchor_state.x,
                anchor_state.y,
                anchor_state.diameter,
                anchor_state.diameter,
                self._screen_rects_logical(),
            ):
                logger.warning(
                    "layout 记录的快捷菜单锚点坐标 (%d, %d) 落到屏幕之外，保持默认位置",
                    anchor_state.x,
                    anchor_state.y,
                )
                anchor_pos = None
            self._menu_anchor.apply_layout(
                diameter=anchor_state.diameter, pos=anchor_pos, locked=anchor_state.locked
            )
            anchor_desc = (
                f"pos={anchor_pos!r}，diameter={self._menu_anchor.diameter}，"
                f"locked={self._menu_anchor.locked}"
            )
        logger.info(
            "布局已恢复：流式窗口 %dx%d（锁定=%s，offset=%s），截图窗口 %d 个，"
            "快捷键模式=%s，副作用日志=%s，锚点（%s）",
            self.width,
            self.height,
            self._locked,
            self._user_offset,
            self._quick_menu.window_count,
            self._hotkey_mode.enabled,
            choice_restored,
            anchor_desc,
        )

    def _restore_screenshot_windows(
        self, entries: tuple[layout.ScreenshotWindowLayout, ...]
    ) -> None:
        """按创建序恢复截图窗口（需求：自动依次创建、计入上限、效果与快捷菜单创建一致）。

        记录坐标落到当前任一屏幕之外（分辨率/显示器数量变化）时该窗回退
        与新建相同的级联定位（尺寸钳制后保留）；restore_window 返回 None
        （上限/布局锁定拒绝）即停止，剩余条目一并放弃。
        """
        if not entries:
            return
        screens = self._screen_rects_logical()
        restored = 0
        for entry in entries:
            width, height = layout.clamp_size(
                entry.width,
                entry.height,
                layout.MIN_SCREENSHOT_WINDOW_WIDTH,
                layout.MIN_SCREENSHOT_WINDOW_HEIGHT,
            )
            pos: tuple[int, int] | None = None
            if layout.rect_intersects_any_screen(entry.x, entry.y, width, height, screens):
                pos = (entry.x, entry.y)
            else:
                logger.warning(
                    "layout 记录的截图窗口坐标 (%d, %d) 落到屏幕之外，回退级联定位",
                    entry.x,
                    entry.y,
                )
            if self._quick_menu.restore_window(width, height, locked=entry.locked, pos=pos) is None:
                break
            restored += 1
        logger.info("布局恢复：已恢复 %d/%d 个截图窗口", restored, len(entries))

    def _screen_rects_logical(self) -> list[tuple[int, int, int, int]]:
        """全部屏幕的可用区域矩形（Qt 逻辑坐标；与截图窗/日志窗恢复坐标
        同一单位口径）。无屏幕（极端环境）回退 1920×1080 兜底。"""
        rects = [
            (geo.x(), geo.y(), geo.width(), geo.height())
            for screen in QApplication.screens()
            for geo in (screen.availableGeometry(),)
        ]
        if not rects:  # pragma: no cover - 无显示环境兜底
            rects.append((0, 0, 1920, 1080))
        return rects

    def _persist_layout(self) -> None:
        """退出时把当前窗口状态写入 layout.json（需求 future_恢复布局.txt）。

        仅 ``_shutdown`` 调用（全部退出路径的唯一汇聚点：托盘/快捷菜单/
        控制台 q/游戏关闭监控，Qt 主线程、窗口尚未销毁）。快照不读可见性：
        托盘「隐藏窗口」期间被隐藏的窗口照常记录几何与锁定，恢复侧一律
        直接显示；写盘失败只记日志，不影响退出流程；崩溃等未走 _shutdown
        的路径不保存（保留上次正常退出的值）。
        """
        path = layout.layout_path_for(self._game_dir or None)
        if path is None:
            return
        stream_abs_rect = None
        try:
            title_rect = win32api.window_rect(self._title_hwnd)
            body_rect = win32api.window_rect(self._body_hwnd)
            stream_abs_rect = (
                min(title_rect[0], body_rect[0]),
                min(title_rect[1], body_rect[1]),
                max(title_rect[2], body_rect[2]),
                max(title_rect[3], body_rect[3]),
            )
        except Exception:  # pragma: no cover - 窗口已销毁等竞态
            stream_abs_rect = None
        screenshots = []
        for window in self._quick_menu.screenshot_windows():
            geo = window.geometry()
            screenshots.append((geo.x(), geo.y(), geo.width(), geo.height(), window.is_locked))
        choice = self._choice_log_window
        choice_rect = None
        choice_locked = False
        if choice is not None:
            geo = choice.geometry()
            choice_rect = (geo.x(), geo.y(), geo.width(), geo.height())
            choice_locked = choice.is_locked
        # 快捷菜单锚点（Qt 全局逻辑坐标，与截图窗/日志窗同一保存口径）
        anchor_geo = self._menu_anchor.geometry()
        payload = layout.collect_layout(
            stream_width=self.width,
            stream_height=self.height,
            stream_locked=self._locked,
            stream_user_offset=self._user_offset,
            stream_abs_rect=stream_abs_rect,
            screenshot_windows=screenshots,
            hotkey_mode=self._hotkey_mode.enabled,
            choice_log_open=choice is not None,
            choice_log_rect=choice_rect,
            choice_log_locked=choice_locked,
            anchor_x=anchor_geo.x(),
            anchor_y=anchor_geo.y(),
            anchor_diameter=self._menu_anchor.diameter,
            anchor_locked=self._menu_anchor.locked,
        )
        layout.save_layout(path, payload)

    @property
    def hwnd(self) -> int:
        return self._body_hwnd

    @property
    def visible(self) -> bool:
        return self._visible

    # ------------------------------------------------------------ 主循环

    def run(self) -> None:
        """启动 Qt 事件循环（阻塞）。返回即代表窗口已销毁。"""
        self._drain_timer.start()
        self._follow_timer.start()
        self._start_auto_translate()
        try:
            self._app.exec()
        finally:
            self._closed = True
            logger.debug("流式悬浮窗已销毁")

    def close(self) -> None:
        """从任意线程请求关闭（清理兜底路径）。"""
        try:
            self._app.quit()
        except Exception:  # pragma: no cover - 已销毁
            pass

    def _shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        # 布局快照必须在任何窗口关闭之前完成（需求 future_恢复布局.txt：
        # 退出时记录当前窗口状态）；不读可见性——托盘「隐藏窗口」期间隐藏
        # 的窗口照常记录几何与锁定，恢复侧一律直接显示
        self._persist_layout()
        self._tray.shutdown()  # 先移除托盘图标，避免退出过程中用户再点托盘
        self._translation_seq += 1  # 文本域旧结果作废（兼容既有世代号）
        self._abort_all_lanes("窗口关闭")
        stop = self._menu_prompt_stop
        if stop is not None:
            stop.set()  # Menu 提问独立翻译线程尽快结束（daemon，结果已作废）
        self._cancel_pending_click()
        for timer in (
            self._drain_timer,
            self._follow_timer,
            self._click_timer,
            self._auto_timer,
            self._record_timer,
        ):
            try:
                timer.stop()
            except Exception:  # pragma: no cover
                pass
        if self._translation_store is not None:
            self._translation_store.close()
            self._translation_store = None
        if self._screenshot_store is not None:
            self._screenshot_store.close()
            self._screenshot_store = None
        if self._song_store is not None:
            self._song_store.close()
            self._song_store = None
        if self._chat_store is not None:
            self._chat_store.close()
            self._chat_store = None
        if self._asr_store is not None:
            self._asr_store.close()
            self._asr_store = None
        self._hotkey_mode.shutdown()
        self._remote_screenshot.shutdown()  # 遥控截图 A/B 随退出销毁（幂等）
        self._mouse_lock.shutdown()  # 必须先于退出解除 ClipCursor，否则鼠标被永久限制
        self._video_recorder.shutdown()  # 录制中则同步停止并完成合并收尾
        self._asr_rt.shutdown()  # 实时识别开启则静默停止并释放互斥槽
        # 视频剪辑窗口：close()（非 deleteLater）触发 closeEvent——停播放
        # 引擎/SDL 渲染线程/卸载日志面板；渲染线程未停会阻塞进程退出
        if self._video_clip_window is not None:
            try:
                self._video_clip_window.close()
            except Exception:  # pragma: no cover
                pass
            self._video_clip_window = None
        if self._prebuild_window is not None:
            try:
                self._prebuild_window.close()  # closeEvent 内限时收束在途任务
            except Exception:  # pragma: no cover
                pass
            self._prebuild_window = None
        if self._settings_window is not None:
            try:
                self._settings_window.close()
            except Exception:  # pragma: no cover
                pass
            self._settings_window = None
        if self._choice_log_window is not None:
            try:
                self._choice_log_window.close()
            except Exception:  # pragma: no cover
                pass
            self._choice_log_window = None
        self._quick_menu.close_all()
        self._menu_anchor.close()  # 快捷菜单锚点随退出销毁
        self._menu_anchor.deleteLater()
        if self._history_window is not None:
            try:
                self._history_window.deleteLater()
            except Exception:  # pragma: no cover
                pass
            self._history_window = None
        if self._song_history_window is not None:
            try:
                self._song_history_window.deleteLater()
            except Exception:  # pragma: no cover
                pass
            self._song_history_window = None
        if self._chat_history_window is not None:
            try:
                self._chat_history_window.deleteLater()
            except Exception:  # pragma: no cover
                pass
            self._chat_history_window = None
        if self._translation_history_window is not None:
            try:
                self._translation_history_window.deleteLater()
            except Exception:  # pragma: no cover
                pass
            self._translation_history_window = None
        if self._chat_window is not None:
            try:
                self._chat_window.deleteLater()
            except Exception:  # pragma: no cover
                pass
            self._chat_window = None
        for window in (self._title_window, self._body_window):
            try:
                window.close()
            except Exception:  # pragma: no cover
                pass
        try:
            self._app.quit()
        except Exception:  # pragma: no cover
            pass

    # ------------------------------------------------------------ 托盘显隐

    def _tray_managed_items(self) -> list[ManagedItem]:
        """托盘受管窗口清单（每次现取；凡隐藏前可见的窗口全部参与快照）。

        条目三态：流式双窗合一条目（必须走 ``_set_visible`` 维护
        ``_visible`` 标志，否则截图翻译的 was_visible 判定与跟随循环状态
        失真）、框选提示窗组（恢复序列含自动化压制帧重放）、其余真实窗口
        逐个直连 QWidget 原语。单例窗口未创建（None）时跳过。
        """
        item = ManagedItem
        items = [
            item(
                lambda: self._visible,
                lambda: self._set_visible(False),
                lambda: self._set_visible(True),
            )
        ]
        items.extend(
            item(w.isVisible, w.hide, w.show) for w in self._quick_menu.screenshot_windows()
        )
        items.append(
            item(
                self._quick_menu.frame_overlay_shown,
                self._quick_menu.hide_frame_overlay,
                self._quick_menu.show_frame_overlay,
            )
        )
        items.extend(
            item(w.isVisible, w.hide, w.show) for w in self._remote_screenshot.managed_windows()
        )
        items.extend(item(w.isVisible, w.hide, w.show) for w in self._mouse_lock.managed_windows())
        for window in (
            self._chat_window,
            self._history_window,
            self._song_history_window,
            self._chat_history_window,
            self._translation_history_window,
            self._asr_history_window,
            self._video_clip_window,
            self._prebuild_window,
            self._settings_window,
            self._choice_log_window,
        ):
            if window is not None:
                items.append(item(window.isVisible, window.hide, window.show))
        return items

    # ------------------------------------------------------------ 队列消费

    def _drain(self) -> None:
        if self._closed:
            return
        try:
            while True:
                kind, payload = self._queue.get_nowait()
                if kind == "say":
                    self._handle_say(payload)
                elif kind == "choice":
                    self._handle_choice(payload)
                elif kind == "choice_pick":
                    self._handle_choice_pick(payload)
                elif kind == "hint":
                    # 正文只保留最新一条内容：提示语同样整段替换显示
                    self._display_live_text(payload)
                elif kind == "status":
                    self._update_title(payload)
                elif kind == "chunk":
                    self._handle_chunk(payload)
                elif kind == "translation":
                    self._handle_translation(payload)
                elif kind == "menu_prompt_result":
                    self._handle_menu_prompt_result(payload)
                elif kind == "screenshot_done":
                    self._handle_screenshot_done(payload)
                elif kind == "screenshot_fail":
                    self._handle_screenshot_fail(payload)
                elif kind == "screenshot_batch_done":
                    self._handle_screenshot_batch_done(payload)
                elif kind == "remote_auto_done":
                    self._handle_remote_auto_done(payload)
                elif kind == "song_recognizing":
                    self._handle_song_recognizing(payload)
                elif kind == "song_done":
                    self._handle_song_done(payload)
                elif kind == "song_fail":
                    self._handle_song_fail(payload)
                elif kind == "asr_rt_delta":
                    self._handle_asr_rt_delta(payload)
                elif kind == "asr_rt_completed":
                    self._handle_asr_rt_completed(payload)
                elif kind == "asr_rt_error":
                    self._handle_asr_rt_error(payload)
                elif kind == "cmd":
                    self._handle_command(payload)
                elif kind == "injected":
                    self._handle_injected()
        except queue.Empty:
            pass
        except Exception:  # pragma: no cover - UI 异常不应终止循环
            logger.exception("处理界面消息时出错")
        try:
            self._pump_display_queue()
        except Exception:  # pragma: no cover - 上屏异常不终止轮询
            logger.exception("上屏队列消费出错")

    def _handle_command(self, command: str) -> None:
        if command == "toggle":
            self._set_visible(not self._visible)
        elif command == "show":
            self._set_visible(True)
        elif command == "hide":
            self._set_visible(False)
        elif command == "dock":
            self._reset_to_dock()
        elif command == "quit":
            if callable(self.on_quit):
                try:
                    self.on_quit()
                except Exception:  # pragma: no cover
                    logger.exception("退出回调失败")
            self._shutdown()

    def _handle_say(self, payload: dict) -> None:
        # 新对话到达：作废未完成的 Menu 合并（迟到的提问翻译结果不再整替
        # 正文，逐条译文的既有呈现随即恢复常态）
        if self._menu_prompt_input is not None or self._menu_prompt_pending_input is not None:
            self._menu_prompt_pending_input = None
            self._menu_prompt_input = None
            self._menu_prompt_state = "idle"
            self._menu_prompt_translated = None
            self._menu_choice_translated = None
            self._menu_prompt_seq += 1
        who = str(payload.get("who") or "")
        what = str(payload.get("what") or "")
        self._last_say = {"who": who, "what": what}
        preview = what.strip()[:20]
        if preview and not self._asr_rt.enabled:
            # 标题提醒：这条对话就是翻译时将发送的文本（不受显示开关影响）；
            # 实时识别开启期间抑制预览（P3）：标题保持「实时语音识别中…」提示
            self._update_title(preview)
        if self._config.show_original_text:
            display_live = getattr(self, "_display_live_text", None)
            if display_live is not None:
                display_live((who + "\n" if who.strip() else "") + what + "\n")
            else:  # 离线 stub
                self._display_text((who + "\n" if who.strip() else "") + what + "\n")
            logger.debug("显示对话：[%s] %s", who or "-", what[:60])
        else:
            # 正文区不刷新，但原文已记录，翻译/自动翻译链路不受影响；
            # 新台词仍推进内容世代，作废旧 API 结果的待上屏帧
            advance = getattr(self, "_advance_content_epoch", None)
            if advance is not None:
                advance(live_render=False)
            # 诊断：上报延迟 = 工具端处理时刻 - 代理发布时刻（ts 同一时钟源），
            # 用于定量区分「捕获晚 / 传输晚 / 触发晚」；异常或越界时降级为未知
            try:
                delay_ms = (time.time() - float(payload.get("ts"))) * 1000
                delay_text = (
                    f"；上报延迟={delay_ms:.1f}ms"
                    if 0 <= delay_ms < 10 * 60 * 1000
                    else "；上报延迟=未知"
                )
            except (TypeError, ValueError):
                delay_text = "；上报延迟=未知"
            logger.debug(
                "已捕获对话（show_original_text=false，正文区不更新）：[%s] %s%s",
                who or "-",
                what[:60],
                delay_text,
            )
        # 事件驱动触发：新捕获的对话到达即评估自动翻译（不再等下一个轮询 tick，
        # 缩短「台词显示→译文上屏」的感知延迟；条件判断与轮询版共用）
        self._auto_translate_check(immediate=True)

    def _display_text(self, text: str) -> None:
        """用打字机方式整段替换正文内容（窗口只保留最新一条，不累积历史）。

        实时语音识别开启期间抑制改写（P3 决议）：识别文本是正文唯一写者，
        对话原文/提示/选项/自动化缓存命中等非 API 内容不得覆盖实时识别画面。
        """
        if self._asr_rt.enabled:
            logger.debug("实时语音识别开启期间抑制正文改写")
            return
        self._stream_seq = 0
        self._body_window.begin_stream()
        self._body_window.feed_text(text)

    def _display_segmented(self, segments) -> None:
        """按（色块, 文本）段落整段替换正文内容（多瞄准器汇总上屏出口）。

        ASR 抑制守卫与 :meth:`_display_text` 一致（实时识别开启期间不改写，
        同时避免色块 token 与 ``replace_stream`` 差分基准冲突）；清屏后经
        ``feed_segments`` 逐段入队（打字机节拍消费 token，区域各占新行）。
        """
        if self._asr_rt.enabled:
            logger.debug("实时语音识别开启期间抑制正文改写")
            return
        self._stream_seq = 0
        self._body_window.begin_stream()
        self._body_window.feed_segments(segments)

    # ------------------------------------------------------------ 域通道与上屏仲裁

    def _start_lane(self, domain: str) -> tuple[LaneTicket, threading.Event] | None:
        """占用域内槽位并生成独立 stop 事件；容量满返回 None（局部锁）。"""
        ticket = self._lanes.acquire(domain)
        if ticket is None:
            logger.info("功能域 %s 已满，忽略本次请求（局部锁，不阻塞其他域）", domain)
            return None
        stop = threading.Event()
        self._lane_stops[ticket] = stop
        return ticket, stop

    def _finish_lane(self, ticket: LaneTicket | None) -> None:
        """正常完成：释放域槽位并清理 stop 表（幂等）。"""
        if ticket is None:
            return
        self._lane_stops.pop(ticket, None)
        self._lanes.release(ticket)

    def _abort_lane(self, ticket: LaneTicket | None, reason: str) -> None:
        """中止域请求：置 stop、推进 latest、丢弃该 ticket 的流上屏。"""
        if ticket is None:
            return
        stop = self._lane_stops.pop(ticket, None)
        if stop is not None:
            stop.set()
        self._lanes.abort(ticket)
        self._display_queue.abort_stream(ticket.domain, ticket.seq)
        if ticket.domain == DOMAIN_TRANSLATE:
            self._translating = False
        elif ticket.domain == DOMAIN_SONG:
            self._recognizing = False
        logger.info("已中止功能域请求（%s#%d，%s）：结果作废", ticket.domain, ticket.seq, reason)

    def _active_lane(self, domain: str) -> LaneTicket | None:
        """域内当前在途 ticket（容量 1 的域最多一个）。"""
        for ticket in self._lanes.active():
            if ticket.domain == domain:
                return ticket
        return None

    def _abort_content_lanes(self, reason: str) -> None:
        """中止与游戏正文相关的未完成域（双击/退出）。

        覆盖文本翻译、手动截图、批量截图、遥控自动化、听歌识曲；对话/
        剪辑不随正文交互打断。同时丢弃这些域的待上屏帧。
        """
        domains = (
            DOMAIN_TRANSLATE,
            DOMAIN_SCREENSHOT,
            DOMAIN_SCREENSHOT_BATCH,
            DOMAIN_REMOTE_AUTO,
            DOMAIN_SONG,
        )
        for ticket in [t for t in self._lanes.active() if t.domain in domains]:
            self._abort_lane(ticket, reason)
        for domain in domains:
            self._display_queue.cancel_lane(domain)

    def _abort_all_lanes(self, reason: str) -> None:
        """退出收尾：置全部 stop、清空域通道与上屏队列。"""
        for ticket in self._lanes.active():
            stop = self._lane_stops.pop(ticket, None)
            if stop is not None:
                stop.set()
        self._lanes.reset()
        self._translating = False
        self._recognizing = False
        self._chat_busy = False
        self._display_queue.clear()
        logger.info("已中止全部功能域请求（%s）", reason)

    def _is_any_api_busy(self) -> bool:
        """兼容查询（仅供实时识别开启校验）：任意域或旧标志在途即为真。"""
        return bool(
            self._translating or self._recognizing or self._chat_busy or self._lanes.total()
        )

    def _acquire_clip_slot(self) -> None:
        """剪辑域槽（QThread 调用）：不阻塞前台；重复调用幂等。"""
        if self._clip_ticket is not None:
            return
        self._clip_ticket = self._lanes.acquire(DOMAIN_CLIP)
        if self._clip_ticket is None:
            logger.info("剪辑域槽位已满：窗口内任务继续，但不登记在途")

    def _release_clip_slot(self) -> None:
        ticket = self._clip_ticket
        if ticket is not None:
            self._lanes.release(ticket)
            self._clip_ticket = None

    def _acquire_asr_rt_slot(self) -> None:
        """实时识别会话域槽（阶段二启用）：仅登记生命周期，不阻塞其他域。"""
        if self._asr_rt_ticket is not None:
            return
        self._asr_rt_ticket = self._lanes.acquire(DOMAIN_ASR_RT)

    def _release_asr_rt_slot(self) -> None:
        ticket = self._asr_rt_ticket
        if ticket is not None:
            self._lanes.release(ticket)
            self._asr_rt_ticket = None

    def _advance_content_epoch(self, *, live_render: bool) -> None:
        """推进游戏内容世代：作废旧 API 显示；live 上屏同时重置停留计时。"""
        self._content_epoch += 1
        self._display_queue.drop_epoch_before(self._content_epoch)
        self._display_queue.cancel_all_streams()
        self._stream_seq = 0
        if live_render:
            self._display_queue.mark_live_render()

    def _display_live_text(self, text: str) -> None:
        """游戏原文/选项/提示等 live 内容：立即上屏并抢占 API 待显示帧。"""
        self._advance_content_epoch(live_render=True)
        self._display_text(text)

    def _body_is_typing(self) -> bool:
        return bool(getattr(self._body_window, "is_typing", False))

    def _body_is_reviewing(self) -> bool:
        return not bool(getattr(self._body_window, "is_following", True))

    @staticmethod
    def _ticket_seq(ticket: LaneTicket | int) -> int:
        return ticket.seq if isinstance(ticket, LaneTicket) else int(ticket)

    def _enqueue_api_text(
        self,
        lane: str,
        ticket: LaneTicket | int,
        epoch: int,
        text: str,
        title: str | None = None,
        *,
        content_coupled: bool = True,
    ) -> bool:
        """API 文本结果入上屏队列；内容世代过期则丢弃显示（不改标题）。"""
        if not text:
            return False
        if content_coupled and epoch < self._content_epoch:
            logger.info(
                "API 文本结果已过期（%s#%s，epoch=%s，当前=%s），跳过上屏",
                lane,
                self._ticket_seq(ticket),
                epoch,
                self._content_epoch,
            )
            return False
        self._display_queue.enqueue(
            DisplayFrame(
                lane=lane,
                ticket=self._ticket_seq(ticket),
                epoch=epoch,
                text=text,
                title=title,
                content_coupled=content_coupled,
            )
        )
        return True

    def _enqueue_api_segments(
        self,
        lane: str,
        ticket: LaneTicket | int,
        epoch: int,
        segments,
        title: str | None = None,
    ) -> bool:
        """API 分段（带色块）结果入上屏队列；世代过期则丢弃。"""
        if not segments:
            return False
        if epoch < self._content_epoch:
            logger.info(
                "API 分段结果已过期（%s#%s，epoch=%s，当前=%s），跳过上屏",
                lane,
                self._ticket_seq(ticket),
                epoch,
                self._content_epoch,
            )
            return False
        self._display_queue.enqueue(
            DisplayFrame(
                lane=lane,
                ticket=self._ticket_seq(ticket),
                epoch=epoch,
                segments=list(segments),
                title=title,
            )
        )
        return True

    def _feed_api_stream(
        self,
        lane: str,
        ticket: LaneTicket | int,
        epoch: int,
        text: str,
    ) -> None:
        """流式增量：获得正文所有权后逐块直出，否则由队列缓存。"""
        if not text or epoch < self._content_epoch:
            return
        seq = self._ticket_seq(ticket)
        now_text = self._display_queue.feed_stream(lane, seq, text, epoch=epoch)
        if now_text is None:
            return
        if self._stream_seq != seq:
            self._stream_seq = seq
            self._body_window.begin_stream()
        self._body_window.feed_text(now_text)

    def _finish_api_stream(
        self,
        lane: str,
        ticket: LaneTicket | int,
        text: str,
        title: str | None = None,
    ) -> None:
        """流结束：正在显示则立即更新终态标题；仍在排队则随帧上屏。"""
        seq = self._ticket_seq(ticket)
        displayed = self._display_queue.finish_stream(lane, seq, text, title)
        if displayed and title:
            self._update_title(title)

    def _fail_api_stream(
        self, lane: str, ticket: LaneTicket | int, title: str = "翻译失败"
    ) -> None:
        """流失败：释放正文所有权/丢弃排队帧，并按既有文案提示。"""
        self._display_queue.abort_stream(lane, self._ticket_seq(ticket))
        self._update_title(title)

    def _pump_display_queue(self) -> None:
        """上屏队列消费（主线程，_drain 每 tick 一次）：取一帧渲染。"""
        if self._closed:
            return
        self._display_queue.set_hold(self._config.display_hold_seconds)
        frame = self._display_queue.pop_ready(
            time.monotonic(),
            typing=self._body_is_typing(),
            reviewing=self._body_is_reviewing(),
            visible=self._visible,
            suppressed=self._screenshot_suppress,
        )
        if frame is None:
            return
        if frame.segments:
            self._render_segments(frame.segments)
        else:
            self._render_text(frame.text, stream_ticket=frame.ticket if frame.stream else None)
        if frame.title:
            self._update_title(frame.title)
        logger.debug(
            "上屏队列消费：lane=%s ticket=%s stream=%s",
            frame.lane,
            frame.ticket,
            frame.stream,
        )

    def _render_text(self, text: str, *, stream_ticket: int | None = None) -> None:
        self._stream_seq = stream_ticket or 0
        self._body_window.begin_stream()
        self._body_window.feed_text(text)

    def _render_segments(self, segments) -> None:
        self._stream_seq = 0
        self._body_window.begin_stream()
        self._body_window.feed_segments(segments)

    def _handle_choice(self, payload: dict) -> None:
        """分支选项出现：标题显示选项预览，翻译目标切换为选项文本本身。

        正文呈现（两种模式译文侧一致）：提问由注入侧解析紧邻 Say/caption
        得到（choice 事件的 what），先无条件登记进合并链路——与选项译文
        整合为一段一次性整替（打字机呈现，见 translate_flow）；``show_original_text=true``
        时额外先显示「提问原文 + 编号选项列表」的原文合并段，译文就绪后
        被合并译文整段替换；false 时正文在译文就绪前保持上一条内容。
        无前置提问时 what 为空、仅显示选项列表；选项翻译目标（编号拼接，
        兼作缓存键）与去重重置照常；选择后的「→ 已选择：…」提示不受影响。
        """
        items = [str(item).strip() for item in (payload.get("items") or []) if str(item).strip()]
        who = str(payload.get("who") or "").strip()
        what = str(payload.get("what") or "").strip()
        choice_text = choice_translation_text(items)
        if choice_text:
            self._last_say = {"who": "", "what": choice_text}
            # 允许自动翻译重新评估该选项文本：同一菜单重放/载入时缓存命中
            # 直接上屏，首次出现则发起流式翻译（下个轮询间隔内生效）
            self._last_translation_input = None
        # 两种模式统一登记该菜单提问（原文，空串=无提问菜单）：译文合并
        # 共用同一套链路（解析/抑制/整合/呈现），show_original_text 仅决定
        # 是否先显示一段原文合并
        self._menu_prompt_pending_input = what
        self._menu_prompt_seq += 1  # 新菜单：作废在途提问线程的迟到结果
        self._menu_prompt_input = None
        self._menu_prompt_state = "idle"
        self._menu_prompt_translated = None
        self._menu_choice_translated = None
        # 新选项菜单同样是新游戏内容：推进世代，作废旧 API 待上屏帧
        advance = getattr(self, "_advance_content_epoch", None)
        if advance is not None:
            advance(live_render=False)
        if self._config.show_original_text:
            lines = ([what] if what else []) + [
                f"{number}. {item}" for number, item in enumerate(items, 1)
            ]
            if any(line.strip() for line in lines):
                queue = getattr(self, "_display_queue", None)
                if queue is not None:
                    queue.mark_live_render()
                self._display_text("\n".join(lines) + "\n")
        if not self._asr_rt.enabled:  # 实时识别开启期间抑制标题预览（P3）
            if items:
                self._update_title("选项：" + " / ".join(items))
            else:
                self._update_title("出现选项")
        if not self._config.show_original_text:
            logger.debug(
                "已捕获分支选项（show_original_text=false，正文区不更新）：%s",
                " / ".join(items) or "<空>",
            )
        effects = payload.get("effects")
        if not isinstance(effects, list):
            effects_desc = "None（agent 端采集降级）"
        else:
            counts = [len(block) if isinstance(block, list) else -1 for block in effects]
            effects_desc = f"{len(effects)} 项，语句数 {counts}"
        logger.info(
            "出现分支选项（%d 项）：%s；提问/上下文：[%s] %s；翻译目标=%d 字；effects=%s",
            len(items),
            " / ".join(items) or "<空>",
            who or "-",
            what[:60],
            len(choice_text),
            effects_desc,
        )
        # 选项副作用日志（纯旁路）：独立累积，不进正文窗、不进翻译缓存与
        # 去重；effects=None（agent 端采集降级）时条目仅记录选项文本
        appended = self._choice_log.append_menu(
            items,
            effects=effects,
            who=who,
            what=what,
            ts=payload.get("ts"),
        )
        if not appended:
            logger.debug("副作用日志：未新增条目（同指纹时间窗合并或选项为空）")
        if self._choice_log_window is not None:
            self._choice_log_window.refresh()

    def _handle_choice_pick(self, payload: dict) -> None:
        """玩家做出选择：正文追加结果提示行，标题同步更新（不清屏）。"""
        try:
            index = int(payload.get("index", -1))
        except (TypeError, ValueError):
            index = -1
        caption = str(payload.get("caption") or "").strip()
        label = f"{index}. {caption}" if index >= 0 and caption else (caption or "未知选项")
        if not self._asr_rt.enabled:  # 实时识别开启期间抑制正文追加与标题预览（P3）
            self._body_window.feed_text(f"→ 已选择：{label}\n")
            self._update_title(f"已选择：{label}")
        logger.info(
            "玩家做出选择：%s；预测翻转=%s",
            label,
            "成功" if self._choice_log.mark_picked(index, caption) else "未命中（停留预测态）",
        )
        if self._choice_log_window is not None:
            self._choice_log_window.refresh()

    def _handle_chunk(self, payload: dict) -> None:
        if self._menu_prompt_input is not None:
            # Menu 合并期间增量不入正文：选项译文随 _handle_translation 与
            # 提问译文整合后一次性整替上屏
            return
        if self._config.translate_window_style == 2:
            # style=2 整段汇总上屏（已确认决议）：增量不入正文，整条译文
            # 收完后由 _handle_translation 整段替换显示（翻译期间正文
            # 保持上一条内容不变）
            return
        ticket = payload.get("ticket")
        lanes = getattr(self, "_lanes", None)
        if lanes is not None and isinstance(ticket, LaneTicket):
            if not lanes.is_latest(ticket):
                logger.debug("翻译增量已过期（%s#%d），丢弃", ticket.domain, ticket.seq)
                return
            epoch = int(payload.get("epoch", self._content_epoch))
            self._feed_api_stream(DOMAIN_TRANSLATE, ticket, epoch, str(payload.get("text") or ""))
            return
        # 兼容旧 stub / 旧 payload：按文本域世代号判定，直接喂正文
        seq = payload.get("seq")
        if seq != self._translation_seq:
            logger.debug("翻译增量已过期（seq=%s，当前=%s），丢弃", seq, self._translation_seq)
            return
        body = getattr(self, "_body_window", None)
        if body is None:
            return
        if self._stream_seq != seq:  # 该轮译文的第一个增量：清屏开新流
            self._stream_seq = seq
            body.begin_stream()
        body.feed_text(str(payload.get("text") or ""))

    def _update_title(self, text: str) -> None:
        """标题窗状态文案的唯一出口：随交互状态动态更新，变化时写入日志。"""
        if self._title_text == text:
            return
        self._title_text = text
        self._title_window.set_text(text)
        logger.debug("标题窗状态更新：%s", text)

    def _set_visible(self, visible: bool) -> None:
        try:
            if visible:
                self._title_window.show()
                self._body_window.show()
            else:
                self._title_window.hide()
                self._body_window.hide()
        except Exception:  # pragma: no cover
            return
        self._visible = visible
        logger.debug("流式悬浮窗可见性：%s", visible)
