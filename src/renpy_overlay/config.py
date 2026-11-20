"""本地配置（config.json）：位于项目根目录，首次运行时自动创建。

设计原则：配置问题绝不导致工具崩溃 —— 文件缺失时写出默认值；读取失败、
JSON 非法、字段类型不对时逐项回退默认值并记录日志（不回写用户的坏文件，
以免覆盖手工编辑的内容）。

当前配置项（与 ``AppConfig`` 字段一一对应）::

    {
      "auto_translate": true,             # 自动翻译开关（仅悬浮窗锁定状态生效，默认开启）
      "auto_translate_interval": 1.0,     # 自动翻译轮询间隔（秒）
      "show_original_text": false,        # 悬浮窗正文区是否随对话显示游戏原文（默认关闭）
      "translation_cache_size_kb": 512,   # 内存翻译缓存上限（KB）
      "api_base_url": "http://127.0.0.1:1234",  # OpenAI 兼容 API 地址
      "api_timeout": 30.0,                # 请求超时（秒）
      "model": "",                        # 模型代号；空 = 自动用 /v1/models 的第一个
      "system_prompt": "...",             # 系统提示词（默认见 translator.DEFAULT_SYSTEM_PROMPT）
      "api_key": "",                      # API Key；空 = 不携带鉴权头
      "api_base_url_chat": "",            # AI 对话窗独立 API 基址；空 = 跟随主链路 api_base_url
      "model_chat": "",                   # AI 对话窗模型；空 = 跟随主链路 model
      "api_key_chat": "",                 # AI 对话窗的 API Key（留空则跟随主链路 api_key）
      "enable_thinking": false,           # 模型思考（reasoning）模式开关，默认关闭
      "reasoning_effort": "none",         # 关闭思考时的 reasoning_effort 取值
      "stream_window_width": 1000,        # 流式正文窗宽度（像素，被游戏窗口宽度钳制）
      "stream_window_height": 200,        # 流式正文窗高度（像素）
      "stream_window_font_size": 18,      # 流式正文窗字号（像素）
      "stream_window_line_spacing": 1.15, # 流式正文行距倍数
      "stream_window_title_font_size": 12, # 流式标题窗字号（像素）
      "stream_window_title_gap": 2,       # 标题窗与正文窗的间距（像素）
      "translate_window_style": 1,        # 流式输出窗口样式（1=当前样式；2=半透明黑色悬浮窗新样式）
      "body_fill_color": "#FFFFFF",       # 流式文字填充色（样式 1 的标题与正文；十六进制 #RGB/#RRGGBB）
      "chat_window_width": 1000,          # AI 对话窗宽度（像素；缺省回退流式正文窗宽度）
      "chat_window_height": 200,          # AI 对话窗高度（像素；缺省回退流式正文窗高度）
      "screenshot_compress_percent": 10,  # 截图翻译发送 API 前的等比压缩百分比（像素面积比）
      "recording_duration": 8,            # 听歌识曲录制系统音频的时长（秒）
      "hotkey_main": "alt+t",             # 快捷键模式主开关键（全局热键，Alt+T；不含 Ctrl 以规避 Ren'Py 持续快进）
      "hotkey_window_1": "1",             # 红截图窗口的全局热键
      "hotkey_window_2": "2",             # 红橙截图窗口的全局热键
      "hotkey_window_3": "3",             # 橙截图窗口的全局热键
      "hotkey_window_4": "4",             # 橙黄截图窗口的全局热键
      "hotkey_window_5": "5",             # 黄截图窗口的全局热键
      "hotkey_window_6": "6",             # 黄绿截图窗口的全局热键
      "hotkey_window_7": "7",             # 绿截图窗口的全局热键
      "hotkey_window_8": "8",             # 蓝绿截图窗口的全局热键
      "hotkey_window_9": "",              # 蓝截图窗口的全局热键（默认未绑定）
      "hotkey_window_10": "",             # 蓝紫截图窗口的全局热键（默认未绑定）
      "hotkey_window_11": "",             # 紫截图窗口的全局热键（默认未绑定）
      "hotkey_window_12": "",             # 紫红截图窗口的全局热键（默认未绑定）
      "hotkey_mouse_escape": "alt+o",     # 锁鼠标区域的逃脱快捷键（全局热键，Alt+O；不含 Ctrl 以规避 Ren'Py 持续快进）
      "api_base_url_vision": "",          # 视觉链路独立 API 基址；空 = 跟随主链路 api_base_url
      "model_vision": "",                 # 视觉（识图）模型；空 = 自动向 /v1/models 发现（需 vision 能力）
      "api_key_vision": "",               # 视觉链路的 API Key（留空则不携带鉴权头）
      "screenshot_prompt": "...",         # 截图翻译首轮指令（默认见 prompts.DEFAULT_SCREENSHOT_PROMPT）
      "screenshot_retry_prompt": "...",   # 译文疑似未翻译时的强化重试指令（默认见 prompts.RETRY_SCREENSHOT_PROMPT）
      "screenshot_verify_translation": true, # 译文校验（CJK 占比）；目标语言非中文时建议关闭
      "api_base_url_asr": "https://dashscope.aliyuncs.com/compatible-mode/v1",  # 非实时 ASR 固定默认 DashScope 兼容端点
      "model_asr": "qwen3-asr-flash",     # 非实时 ASR 固定模型（留空/缺键自动落到该值）
      "api_key_asr": "",                  # 非实时 ASR API Key（留空则跟随主链路 api_key，入口会提示）
      "api_base_url_asr_rt": "",         # 实时 ASR API 基址（需 DashScope；不回退其它链路，留空即不可用）
      "model_asr_rt": "qwen-audio-3.0-asr-flash-streaming",  # 实时 ASR 模型（固定；DashScope WS 专用）
      "api_key_asr_rt": "",              # 实时语音识别的 API Key（不回退其它链路，留空即不可用）
      "fullscreen_mode": "sdl",           # 视频剪辑全屏渲染路径：sdl=SDL 独立窗口（默认）/ qt=Qt 顶层回退
      "subtitle_system_prompt": "...",    # 一键字幕翻译系统提示词（默认见 prompts.SUBTITLE_ZH_SYSTEM_PROMPT）
      "subtitle_max_line_chars": 16,      # 一键字幕每行最大字符数（中文 16；英文建议 32-42）
      "remote_screenshot_enable": true,   # 遥控截图开关（快捷键模式期间生成 A/B 触发/对准小圆窗）
      "remote_screenshot_hide": true,     # 遥控截图初始隐藏（菜单初始「显示遥控器」，快捷键模式不自动显示 A/B）
      "remote_screenshot_interval": 0.5,  # 遥控器自动化:周期截图间隔(秒)
      "remote_cache_size_count": 50,      # 遥控器自动化:内存循环队列缓存条数(签名↔译文)
      "remote_signature_algo": 1,         # 遥控器自动化:画面签名算法(1=精确哈希默认;2=感知签名)
      "remote_auto_store_enable": false,  # 遥控器自动化:成功后原图/缩略图是否写入 game_screenshot(默认不入库)
      "remote_screenshot_aimer_count": 1,  # 遥控截图瞄准器数量（各自装填不同截图区域；先到先得；改后需重启）
      "remote_screenshot_diameterA": 50,  # 遥控截图窗口 A（触发器）直径（像素）
      "remote_screenshot_diameterB": 50,  # 遥控截图窗口 B（瞄准器）直径（像素）
      "max_concurrency": 4,               # 预构建自适应并发的上限（在途请求数）
      "initial_concurrency": 1,           # 预构建本轮起步并发（保守起步自动爬坡）
      "concurrency_increase_after": 6,    # 连续成功多少条后并发 +1
      "latency_guard_seconds": 15.0,      # 时延闸门：近期中位时延超过此值不再升档
      "circuit_break_threshold": 5,       # 连续端点不可达多少条后熔断
      "retries": 2,                       # 预构建单条普通失败的最大重试次数
      "include_tl_strings": true,         # 预构建是否把 game/tl/ 下的翻译文件纳入扫描
      "tl_langs": [],                     # 预构建 tl 语言过滤；空列表 = 全部语言
      "last_game_dir": "",                # 预构建上次选择的游戏目录（启动时预填）
      "quick_menu_anchor_diameter": 40,   # 快捷菜单锚点圆形窗口直径（像素）
      "screenshot_api_concurrency": 3,    # 批量截图并发请求上限（遥控批量/自动化多瞄准器；1=串行）
      "display_hold_seconds": 1.2,        # 上屏队列最短停留秒数（0=几乎立即替换）
    }
"""

from __future__ import annotations

import json
import logging
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from .prompts import (
    DEFAULT_SCREENSHOT_PROMPT,
    RETRY_SCREENSHOT_PROMPT,
    SUBTITLE_ZH_SYSTEM_PROMPT,
)
from .screenshot.hotkeys import DEFAULT_WINDOW_HOTKEYS, parse_hotkey
from .screenshot.remote_automation import (
    SIGNATURE_ALGO_EXACT,
    SIGNATURE_ALGO_PERCEPTUAL,
)
from .stream.visual import BODY_FILL_COLOR
from .translator import (
    DEFAULT_BASE_URL,
    DEFAULT_REASONING_EFFORT,
    DEFAULT_SYSTEM_PROMPT,
)

logger = logging.getLogger("renpy_overlay.config")

CONFIG_FILENAME = "config.json"

DEFAULT_AUTO_TRANSLATE = True  # 默认开启：锁定状态下自动翻译最新对话
DEFAULT_AUTO_TRANSLATE_INTERVAL = 1.0
DEFAULT_SHOW_ORIGINAL_TEXT = False
DEFAULT_TRANSLATION_CACHE_SIZE_KB = 512
DEFAULT_MODEL = ""  # 空：自动向 /v1/models 查询第一个已加载模型
DEFAULT_API_KEY = ""  # 空：不携带 Authorization 头
#: AI 对话窗口专用链路：基址/模型/密钥三键紧跟主链路 api_key（需求），
#: 仅对话窗口文本请求使用；空值各自独立回退主链路（与 vision / asr 同构）
DEFAULT_API_BASE_URL_CHAT = ""
DEFAULT_MODEL_CHAT = ""
DEFAULT_API_KEY_CHAT = ""
DEFAULT_ENABLE_THINKING = False  # 模型思考（reasoning）模式默认关闭
#: 请求超时（秒）：独立于 translator 的兜底常量（20.0），对慢端点更宽松
DEFAULT_API_TIMEOUT = 30.0
#: 正文窗尺寸（像素）：默认 1000×200，宽度会被游戏窗口宽度钳制
DEFAULT_STREAM_WINDOW_WIDTH = 1000
DEFAULT_STREAM_WINDOW_HEIGHT = 200
DEFAULT_STREAM_WINDOW_FONT_SIZE = 18  # 正文窗字号（像素）
DEFAULT_STREAM_WINDOW_LINE_SPACING = 1.15  # 正文行距倍数
DEFAULT_STREAM_WINDOW_TITLE_FONT_SIZE = 12  # 标题窗字号（像素）
DEFAULT_STREAM_WINDOW_TITLE_GAP = 2  # 标题窗与正文窗间距（像素）
#: 流式输出窗口样式：1=当前样式（默认）；2=半透明黑色悬浮窗新样式；非法值回退 1
DEFAULT_TRANSLATE_WINDOW_STYLE = 1
#: 流式文字填充色（样式 1 的标题与正文）：默认值同源 stream.visual.BODY_FILL_COLOR，
#: 该常量继续作为视觉层的事实来源；非法配置值回退此处
DEFAULT_BODY_FILL_COLOR = BODY_FILL_COLOR
#: 十六进制颜色合法格式：#RGB 或 #RRGGBB（大小写不敏感；渲染层 QColor 直接可用）
COLOR_HEX_PATTERN = re.compile(r"^#[0-9a-fA-F]{3}([0-9a-fA-F]{3})?$")
#: AI 对话窗尺寸：缺省时使用流式正文窗的（配置后）值，默认常量同源
DEFAULT_CHAT_WINDOW_WIDTH = DEFAULT_STREAM_WINDOW_WIDTH
DEFAULT_CHAT_WINDOW_HEIGHT = DEFAULT_STREAM_WINDOW_HEIGHT
#: 截图翻译：发送 API 前副本等比压缩到的像素面积百分比（默认 10%）
DEFAULT_SCREENSHOT_COMPRESS_PERCENT = 10
#: 视觉（识图）链路：基址/模型/密钥三键独立于文本链路；基址空 = 跟随主链路 api_base_url
DEFAULT_API_BASE_URL_VISION = ""
#: 视觉（识图）模型：与文本模型（model）彻底解耦；空 = 自动向 /v1/models 发现首个可用模型
DEFAULT_MODEL_VISION = ""
DEFAULT_API_KEY_VISION = ""  # 空：不携带 Authorization 头
#: 截图强化重试指令默认值（同源 :data:`prompts.RETRY_SCREENSHOT_PROMPT`）
DEFAULT_SCREENSHOT_RETRY_PROMPT = RETRY_SCREENSHOT_PROMPT
#: 截图译文校验默认开启（按 CJK 占比判定；目标语言非中文时应关闭）
DEFAULT_SCREENSHOT_VERIFY_TRANSLATION = True
#: 语音识别（ASR）链路：仅支持阿里云 DashScope compatible-mode 端点；
#: 基址/模型缺键/空串均回退固定值（不再回退主链路：主链路通常是纯文本模型，
#: 回退后必然无法识别音频）；密钥空 = 跟随主链路 api_key（入口会提示风险）
DEFAULT_API_BASE_URL_ASR = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEFAULT_MODEL_ASR = "qwen3-asr-flash"
DEFAULT_API_KEY_ASR = ""
#: 实时语音识别（ASR-RT）链路：基址/密钥不回退（需求确认：留空即不可用），
#: 模型固定为 DashScope 实时 WebSocket 专用模型（缺键/空串均回退固定值）
DEFAULT_API_BASE_URL_ASR_RT = ""
DEFAULT_MODEL_ASR_RT = "qwen-audio-3.0-asr-flash-streaming"
DEFAULT_API_KEY_ASR_RT = ""
#: 视频剪辑全屏渲染路径："sdl"=SDL 独立顶层窗口（默认）；"qt"=Qt 顶层窗口 +
#: 画布重绑保底回退（外部移植方案实测 sdl 更稳，qt 存在窗口不显示风险）
DEFAULT_FULLSCREEN_MODE = "sdl"
#: 一键字幕系统提示词默认值（同源 :data:`prompts.SUBTITLE_ZH_SYSTEM_PROMPT`）
DEFAULT_SUBTITLE_SYSTEM_PROMPT = SUBTITLE_ZH_SYSTEM_PROMPT
#: 一键字幕每行最大字符数（默认 16，与 one_click_subtitle.MAX_LINE_CHARS 一致；
#: 目标为外文时通常需要调大，且要与提示词中的行宽规则同步）
DEFAULT_SUBTITLE_MAX_LINE_CHARS = 16
MIN_SUBTITLE_MAX_LINE_CHARS = 4
MAX_SUBTITLE_MAX_LINE_CHARS = 200
#: 听歌识曲录制系统音频的时长（秒）：参考项目验证值
DEFAULT_RECORDING_DURATION = 8
#: 快捷键模式：主开关键默认 Alt+T（不含 Ctrl 以规避 Ren'Py 持续快进），
#: 窗口键 1-8 默认数字（对应前八色：红/红橙/橙/橙黄/黄/黄绿/绿/蓝绿），
#: 9-12 默认空串（未绑定；空值在配置校验与热键注册阶段均安全跳过）
DEFAULT_HOTKEY_MAIN = "alt+t"
DEFAULT_HOTKEY_WINDOWS = DEFAULT_WINDOW_HOTKEYS
#: 锁鼠标区域：逃脱快捷键默认 Alt+O（功能开启期间全程注册的保底退出，同理不含 Ctrl）
DEFAULT_HOTKEY_MOUSE_ESCAPE = "alt+o"
#: 遥控截图：快捷键模式期间生成的 A/B 触发/瞄准小圆窗（开关 + 各自直径，像素）
DEFAULT_REMOTE_SCREENSHOT_ENABLE = True
#: 用户级显隐初值：true 时进入快捷键模式生成 A/B 后保持隐藏（快捷菜单初始
#: 「显示遥控器」）；默认 true（生成后保持隐藏，此后以用户操作为准）。紧跟 enable（需求）
DEFAULT_REMOTE_SCREENSHOT_HIDE = True
DEFAULT_REMOTE_SCREENSHOT_DIAMETER = 50
#: 直径下限：再小无法瞄准与点击，低于回退默认
MIN_REMOTE_SCREENSHOT_DIAMETER = 20
#: 录制时长下限：过短的采样难以命中 Shazam 指纹库
MIN_RECORDING_DURATION = 3
#: 字号下限：再小就不可辨认；行距下限：小于 1.0 会上下行重叠
MIN_STREAM_FONT_SIZE = 6
MIN_STREAM_LINE_SPACING = 1.0
#: 正文窗尺寸下限：过小无法阅读（与 compute_geometry 的最小宽/高对齐）
MIN_STREAM_WINDOW_WIDTH = 240
MIN_STREAM_WINDOW_HEIGHT = 80
#: 选项副作用日志弹窗尺寸：默认 150×300（窄幅侧栏日志），下限防不可用
DEFAULT_CHOICE_LOG_WINDOW_WIDTH = 150
DEFAULT_CHOICE_LOG_WINDOW_HEIGHT = 300
MIN_CHOICE_LOG_WINDOW_WIDTH = 100
MIN_CHOICE_LOG_WINDOW_HEIGHT = 150
#: 轮询间隔的下限（秒）：过小的值会让 after 循环空转
MIN_AUTO_TRANSLATE_INTERVAL = 0.1
#: 遥控器自动化（future_截图翻译功能补充_遥控截图自动化）：周期截图间隔（秒）
#: 与内存缓存条数，两键置于 remote_screenshot_enable 之后（需求备注）
DEFAULT_REMOTE_SCREENSHOT_INTERVAL = 0.5
DEFAULT_REMOTE_CACHE_SIZE_COUNT = 50
#: 周期间隔下限：过小会让 QTimer 空转（与自动翻译轮询下限同一底线）
MIN_REMOTE_SCREENSHOT_INTERVAL = MIN_AUTO_TRANSLATE_INTERVAL
#: 缓存条数下限：0 条缓存无意义
MIN_REMOTE_CACHE_SIZE_COUNT = 1
#: 遥控器自动化持久化缓存（feat/remote-cache-persist）：数据库缓存开关与条数上限。
#: 默认关闭 = 控制器不接线持久层，「内存缓存 + API」既有行为零变化；持久化是
#: 显式可选增强。上限 40000 覆盖 30000+ 文本量游戏的完整画面空间（每条签名
#: 512B + 译文 < 1KB，满库约 40MB），配合冷端随机水位淘汰使重玩旧章节的
#: 条目不被集中挤出。
DEFAULT_REMOTE_CACHE_PERSIST_ENABLE = False
DEFAULT_REMOTE_CACHE_DB_SIZE_COUNT = 40000
#: 持久化缓存条数下限：0 条无意义（与内存缓存下限同口径）
MIN_REMOTE_CACHE_DB_SIZE_COUNT = 1
#: 遥控器自动化稳定窗口帧数（feat/remote-cache-persist）：判变通过后需连续
#: N 帧与候选相似才提交翻译，过滤打字机逐字输出的中间态（半句翻译与无
#: 价值缓存）。interval=0.5s 下确认窗 (N-1)*0.5s：N=3 → 1.0s，覆盖 Ren'Py
#: 标点停顿 0.1~0.3s 防半句误触发；N=1 退化为现状立即提交。
DEFAULT_REMOTE_SETTLE_FRAMES = 3
#: 稳定帧数下限:1 帧 = 无稳定窗口(现状行为)
MIN_REMOTE_SETTLE_FRAMES = 1
#: 遥控器自动化画面签名算法(双方案并存,启动时构造期注入控制器):
#: 1 = 精确哈希(SHA-256 原始像素摘要,仅像素完全一致判同,默认;
#:     实机对照实验保留:零漏检、零误命中,目标游戏静止画面像素稳定);
#: 2 = 感知签名(32x16 灰度均值网格 + 阈值相似,容忍屏幕噪点/像素偏移)。
#: 合法值集合 {1, 2};其他值回退 1 并记 WARNING。生效时机:启动时读取
#: 一次,运行中修改需重启生效(避免状态机中途换算法导致缓存语义混乱)。
DEFAULT_REMOTE_SIGNATURE_ALGO = SIGNATURE_ALGO_EXACT
#: 遥控器自动化截图翻译成功后是否把原始图/缩略图写入 game_screenshot。
#: 历史行为切换(2026-11-14):最初防库膨胀不入库 → 曾改为成功即落库
#: (便于人工回顾)→ 持久化缓存命中可用后(命中免 API、直接上屏)回归
#: 不入库,防库膨胀;签名缓存写入与译文上屏不受本开关影响。默认关闭;
#: 每次成功收尾现取(reload_config 热重载即时生效),放行入库置 true。
DEFAULT_REMOTE_AUTO_STORE_ENABLE = False
#: 遥控截图瞄准器（窗口 B）数量：多瞄准器各自装填不同截图区域（先到先得），
#: A 单击按区域创建序批量触发截图翻译。上限取可创建的截图区域窗口数
#: （事实来源 layout.MAX_SCREENSHOT_WINDOWS，与 QuickMenu/布局层同源单列）；
#: 修改需重启生效（控制器构造期注入，与直径键同口径）。
#: 因 layout 反向依赖本模块常量（循环导入约束），上限经模块级
#: ``__getattr__`` 惰性解析（访问时 layout 必已完整初始化，任意导入顺序安全）。
DEFAULT_REMOTE_SCREENSHOT_AIMER_COUNT = 1
MIN_REMOTE_SCREENSHOT_AIMER_COUNT = 1


def _max_aimer_count() -> int:
    """瞄准器数量上限（惰性取 layout.MAX_SCREENSHOT_WINDOWS，防循环导入）。"""
    from .layout import MAX_SCREENSHOT_WINDOWS  # noqa: PLC0415 - 防循环导入

    return MAX_SCREENSHOT_WINDOWS


def __getattr__(name: str):
    """惰性解析跨模块常量（仅限不在模块层导入的循环依赖名；外部访问入口）。"""
    if name == "MAX_REMOTE_SCREENSHOT_AIMER_COUNT":
        return _max_aimer_count()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# 预构建自适应并发默认值（出厂值与 config.json 对齐）
DEFAULT_MAX_CONCURRENCY = 4
DEFAULT_INITIAL_CONCURRENCY = 1
DEFAULT_CONCURRENCY_INCREASE_AFTER = 6
DEFAULT_LATENCY_GUARD_SECONDS = 15.0
DEFAULT_CIRCUIT_BREAK_THRESHOLD = 5
DEFAULT_RETRIES = 2
# 预构建扫描范围默认值
DEFAULT_INCLUDE_TL_STRINGS = True
DEFAULT_TL_LANGS: tuple[str, ...] = ()
DEFAULT_LAST_GAME_DIR = ""
#: 预构建并发相关字段的合法范围（越界回退默认值）
MAX_CONCURRENCY_LIMIT = 64
MAX_RETRIES_LIMIT = 10
#: 快捷菜单锚点（future_右键快捷菜单_分离）：独立圆形半透明窗口直径（像素）。
#: 直径为初始默认值，layout.json 记录的直径在恢复时优先（与布局优先于配置的
#: 既定冲突规则一致）
DEFAULT_QUICK_MENU_ANCHOR_DIAMETER = 40
#: 直径下限：再小无法承载图标与点击，低于回退默认（与遥控截图小圆窗同口径）
MIN_QUICK_MENU_ANCHOR_DIAMETER = 20
#: 前台批量截图并发（feat/api-concurrency）：遥控批量与自动化多瞄准器每轮
#: 同时在途的 vision 请求上限；1 = 恢复串行（既有行为）。
DEFAULT_SCREENSHOT_API_CONCURRENCY = 3
MIN_SCREENSHOT_API_CONCURRENCY = 1
MAX_SCREENSHOT_API_CONCURRENCY = 8
#: 上屏仲裁队列最短停留（秒）：新 API 结果替换正文前至少保留的可读时间；
#: 0 = 关闭停留门（仍受打字机/用户回看/世代号约束）。
DEFAULT_DISPLAY_HOLD_SECONDS = 1.2
MIN_DISPLAY_HOLD_SECONDS = 0.0
MAX_DISPLAY_HOLD_SECONDS = 10.0


@dataclass(frozen=True)
class AppConfig:
    """config.json 的解析结果（自动翻译 / 显示 / 缓存 / OpenAI 兼容 API 参数）。"""

    auto_translate: bool = DEFAULT_AUTO_TRANSLATE
    auto_translate_interval: float = DEFAULT_AUTO_TRANSLATE_INTERVAL
    show_original_text: bool = DEFAULT_SHOW_ORIGINAL_TEXT
    translation_cache_size_kb: int = DEFAULT_TRANSLATION_CACHE_SIZE_KB
    api_base_url: str = DEFAULT_BASE_URL
    api_timeout: float = DEFAULT_API_TIMEOUT
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    model: str = DEFAULT_MODEL
    api_key: str = DEFAULT_API_KEY
    # AI 对话窗口专用链路：三键空值各自独立回退主链路（仅对话窗口文本请求）
    api_base_url_chat: str = DEFAULT_API_BASE_URL_CHAT
    model_chat: str = DEFAULT_MODEL_CHAT
    api_key_chat: str = DEFAULT_API_KEY_CHAT
    enable_thinking: bool = DEFAULT_ENABLE_THINKING
    reasoning_effort: str = DEFAULT_REASONING_EFFORT
    # 流式悬浮窗
    stream_window_width: int = DEFAULT_STREAM_WINDOW_WIDTH
    stream_window_height: int = DEFAULT_STREAM_WINDOW_HEIGHT
    stream_window_font_size: int = DEFAULT_STREAM_WINDOW_FONT_SIZE
    stream_window_line_spacing: float = DEFAULT_STREAM_WINDOW_LINE_SPACING
    stream_window_title_font_size: int = DEFAULT_STREAM_WINDOW_TITLE_FONT_SIZE
    stream_window_title_gap: int = DEFAULT_STREAM_WINDOW_TITLE_GAP
    translate_window_style: int = DEFAULT_TRANSLATE_WINDOW_STYLE
    body_fill_color: str = DEFAULT_BODY_FILL_COLOR
    # 选项副作用日志弹窗（固定尺寸，需重启键：与双窗尺寸同类）
    choice_log_window_width: int = DEFAULT_CHOICE_LOG_WINDOW_WIDTH
    choice_log_window_height: int = DEFAULT_CHOICE_LOG_WINDOW_HEIGHT
    # AI 对话（尺寸缺省时回退流式正文窗的配置值）
    chat_window_width: int = DEFAULT_CHAT_WINDOW_WIDTH
    chat_window_height: int = DEFAULT_CHAT_WINDOW_HEIGHT
    # 截图翻译（视觉链路独立于文本链路：基址/模型/密钥三键）
    screenshot_compress_percent: int = DEFAULT_SCREENSHOT_COMPRESS_PERCENT
    api_base_url_vision: str = DEFAULT_API_BASE_URL_VISION
    model_vision: str = DEFAULT_MODEL_VISION
    api_key_vision: str = DEFAULT_API_KEY_VISION
    # 截图翻译提示词与译文校验（默认中文指令；外文目标需自定义并关闭校验）
    screenshot_prompt: str = DEFAULT_SCREENSHOT_PROMPT
    screenshot_retry_prompt: str = DEFAULT_SCREENSHOT_RETRY_PROMPT
    screenshot_verify_translation: bool = DEFAULT_SCREENSHOT_VERIFY_TRANSLATION
    # 语音识别（ASR）：三键追加到视觉三键之后，三种大模型 API 排在一起（需求）
    api_base_url_asr: str = DEFAULT_API_BASE_URL_ASR
    model_asr: str = DEFAULT_MODEL_ASR
    api_key_asr: str = DEFAULT_API_KEY_ASR
    # 实时语音识别（ASR-RT）：三键追加到非实时 ASR 三键之后（需求），不回退
    api_base_url_asr_rt: str = DEFAULT_API_BASE_URL_ASR_RT
    model_asr_rt: str = DEFAULT_MODEL_ASR_RT
    api_key_asr_rt: str = DEFAULT_API_KEY_ASR_RT
    # 视频剪辑（全屏渲染路径：sdl / qt，非法值回退 qt 保底）
    fullscreen_mode: str = DEFAULT_FULLSCREEN_MODE
    # 一键字幕：批量翻译系统提示词与每行字符上限（协议规则须与提示词一致）
    subtitle_system_prompt: str = DEFAULT_SUBTITLE_SYSTEM_PROMPT
    subtitle_max_line_chars: int = DEFAULT_SUBTITLE_MAX_LINE_CHARS
    # 听歌识曲
    recording_duration: int = DEFAULT_RECORDING_DURATION
    # 截图翻译快捷键模式（主开关 + 12 个窗口键，均为全局热键；9-12 默认未绑定）
    hotkey_main: str = DEFAULT_HOTKEY_MAIN
    hotkey_windows: tuple[str, ...] = DEFAULT_HOTKEY_WINDOWS
    # 锁鼠标区域（逃脱快捷键：功能开启期间全程注册的保底退出方式）
    hotkey_mouse_escape: str = DEFAULT_HOTKEY_MOUSE_ESCAPE
    # 遥控截图（快捷键模式期间存在的 A/B 触发/瞄准小圆窗；与主开关相互独立）
    remote_screenshot_enable: bool = DEFAULT_REMOTE_SCREENSHOT_ENABLE
    # 用户级显隐初值（紧跟 enable）：true 时 A/B 生成后保持隐藏，菜单初始「显示遥控器」
    remote_screenshot_hide: bool = DEFAULT_REMOTE_SCREENSHOT_HIDE
    # 遥控器自动化（周期截图翻译：间隔与内存缓存条数，紧跟 enable 之后，需求备注）
    remote_screenshot_interval: float = DEFAULT_REMOTE_SCREENSHOT_INTERVAL
    remote_cache_size_count: int = DEFAULT_REMOTE_CACHE_SIZE_COUNT
    # 遥控器自动化持久化缓存（紧跟内存缓存条数）：数据库两级命中开关与上限
    remote_cache_persist_enable: bool = DEFAULT_REMOTE_CACHE_PERSIST_ENABLE
    remote_cache_db_size_count: int = DEFAULT_REMOTE_CACHE_DB_SIZE_COUNT
    # 稳定窗口帧数:判变通过后连续 N 帧相似才提交(过滤打字机中间态)
    remote_settle_frames: int = DEFAULT_REMOTE_SETTLE_FRAMES
    # 画面签名算法(1=精确哈希默认/2=感知签名;启动时固定,改后需重启)
    remote_signature_algo: int = DEFAULT_REMOTE_SIGNATURE_ALGO
    # 自动化截图成功后原图/缩略图是否入库(默认 False 不入库;每次收尾现取)
    remote_auto_store_enable: bool = DEFAULT_REMOTE_AUTO_STORE_ENABLE
    # 遥控截图瞄准器数量(每个瞄准器须装填不同截图区域,先到先得;改后需重启)
    remote_screenshot_aimer_count: int = DEFAULT_REMOTE_SCREENSHOT_AIMER_COUNT
    remote_screenshot_diameter_a: int = DEFAULT_REMOTE_SCREENSHOT_DIAMETER
    remote_screenshot_diameter_b: int = DEFAULT_REMOTE_SCREENSHOT_DIAMETER
    # 预构建翻译缓存：自适应并发 / 重试 / 熔断 / 扫描范围 / 目录记忆
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY
    initial_concurrency: int = DEFAULT_INITIAL_CONCURRENCY
    concurrency_increase_after: int = DEFAULT_CONCURRENCY_INCREASE_AFTER
    latency_guard_seconds: float = DEFAULT_LATENCY_GUARD_SECONDS
    circuit_break_threshold: int = DEFAULT_CIRCUIT_BREAK_THRESHOLD
    retries: int = DEFAULT_RETRIES
    include_tl_strings: bool = DEFAULT_INCLUDE_TL_STRINGS
    tl_langs: tuple[str, ...] = DEFAULT_TL_LANGS
    last_game_dir: str = DEFAULT_LAST_GAME_DIR
    # 快捷菜单锚点：直径初始默认值（layout.json 记录值恢复时优先）
    quick_menu_anchor_diameter: int = DEFAULT_QUICK_MENU_ANCHOR_DIAMETER
    # 前台 API 并发与上屏仲裁（feat/api-concurrency）
    screenshot_api_concurrency: int = DEFAULT_SCREENSHOT_API_CONCURRENCY
    display_hold_seconds: float = DEFAULT_DISPLAY_HOLD_SECONDS


def default_path() -> Path:
    """默认配置文件路径：项目根目录（与 pyproject.toml 同级）。

    以包文件位置反推项目根（src/renpy_overlay/config.py -> 项目根），
    这样无论从哪个工作目录启动工具都会命中同一份配置；包被安装到
    site-packages 等无法反推的场景回退到当前工作目录。
    PyInstaller 打包后（frozen）包位于临时解包目录，反推无意义，
    固定使用 exe 所在目录，保证配置与 exe 放在一起。
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / CONFIG_FILENAME
    package_root = Path(__file__).resolve().parents[2]
    if (package_root / "pyproject.toml").is_file():
        return package_root / CONFIG_FILENAME
    return Path.cwd() / CONFIG_FILENAME


def update_config_keys(updates: dict, path: Path | None = None) -> bool:
    """合并式更新 config.json 的若干键（读 raw → 改键 → 整文件写回）。

    供设置窗口 / 预构建窗口的单键变更落盘：只改 ``updates`` 中的键，
    未涉及的键（含未知键与手工编辑内容）原样保留。文件不存在或读取
    失败时以空骨架重建（仅写入 updates）；写盘失败记日志返回 False，
    不抛异常（配置问题绝不导致程序崩溃）。
    """
    target = Path(path) if path is not None else default_path()
    raw: dict = {}
    if target.is_file():
        try:
            loaded = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = loaded
        except (OSError, ValueError) as exc:
            logger.warning("读取配置失败（%s），合并写入将重建骨架：%s", target, exc)
    raw.update(updates)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except OSError as exc:
        logger.warning("保存配置失败（%s）：%s", target, exc)
        return False
    logger.info("配置键已更新（%d 项）：%s", len(updates), "、".join(sorted(updates)))
    return True


def _write_defaults(target: Path) -> None:
    payload = {
        "auto_translate": DEFAULT_AUTO_TRANSLATE,
        "auto_translate_interval": DEFAULT_AUTO_TRANSLATE_INTERVAL,
        "show_original_text": DEFAULT_SHOW_ORIGINAL_TEXT,
        "translation_cache_size_kb": DEFAULT_TRANSLATION_CACHE_SIZE_KB,
        "api_base_url": DEFAULT_BASE_URL,
        "model": DEFAULT_MODEL,
        "api_key": DEFAULT_API_KEY,
        "api_base_url_chat": DEFAULT_API_BASE_URL_CHAT,
        "model_chat": DEFAULT_MODEL_CHAT,
        "api_key_chat": DEFAULT_API_KEY_CHAT,
        "api_base_url_vision": DEFAULT_API_BASE_URL_VISION,
        "model_vision": DEFAULT_MODEL_VISION,
        "api_key_vision": DEFAULT_API_KEY_VISION,
        "screenshot_prompt": DEFAULT_SCREENSHOT_PROMPT,
        "screenshot_retry_prompt": DEFAULT_SCREENSHOT_RETRY_PROMPT,
        "screenshot_verify_translation": DEFAULT_SCREENSHOT_VERIFY_TRANSLATION,
        "api_base_url_asr": DEFAULT_API_BASE_URL_ASR,
        "model_asr": DEFAULT_MODEL_ASR,
        "api_key_asr": DEFAULT_API_KEY_ASR,
        "api_base_url_asr_rt": DEFAULT_API_BASE_URL_ASR_RT,
        "model_asr_rt": DEFAULT_MODEL_ASR_RT,
        "api_key_asr_rt": DEFAULT_API_KEY_ASR_RT,
        "fullscreen_mode": DEFAULT_FULLSCREEN_MODE,
        "subtitle_system_prompt": DEFAULT_SUBTITLE_SYSTEM_PROMPT,
        "subtitle_max_line_chars": DEFAULT_SUBTITLE_MAX_LINE_CHARS,
        "enable_thinking": DEFAULT_ENABLE_THINKING,
        "reasoning_effort": DEFAULT_REASONING_EFFORT,
        "api_timeout": DEFAULT_API_TIMEOUT,
        "system_prompt": DEFAULT_SYSTEM_PROMPT,
        "stream_window_width": DEFAULT_STREAM_WINDOW_WIDTH,
        "stream_window_height": DEFAULT_STREAM_WINDOW_HEIGHT,
        "stream_window_font_size": DEFAULT_STREAM_WINDOW_FONT_SIZE,
        "stream_window_line_spacing": DEFAULT_STREAM_WINDOW_LINE_SPACING,
        "stream_window_title_font_size": DEFAULT_STREAM_WINDOW_TITLE_FONT_SIZE,
        "stream_window_title_gap": DEFAULT_STREAM_WINDOW_TITLE_GAP,
        "translate_window_style": DEFAULT_TRANSLATE_WINDOW_STYLE,
        "body_fill_color": DEFAULT_BODY_FILL_COLOR,
        "choice_log_window_width": DEFAULT_CHOICE_LOG_WINDOW_WIDTH,
        "choice_log_window_height": DEFAULT_CHOICE_LOG_WINDOW_HEIGHT,
        "chat_window_width": DEFAULT_CHAT_WINDOW_WIDTH,
        "chat_window_height": DEFAULT_CHAT_WINDOW_HEIGHT,
        "screenshot_compress_percent": DEFAULT_SCREENSHOT_COMPRESS_PERCENT,
        "recording_duration": DEFAULT_RECORDING_DURATION,
        "hotkey_main": DEFAULT_HOTKEY_MAIN,
    }
    for index, hotkey in enumerate(DEFAULT_HOTKEY_WINDOWS, start=1):
        payload[f"hotkey_window_{index}"] = hotkey
    payload["hotkey_mouse_escape"] = DEFAULT_HOTKEY_MOUSE_ESCAPE
    payload["remote_screenshot_enable"] = DEFAULT_REMOTE_SCREENSHOT_ENABLE
    payload["remote_screenshot_hide"] = DEFAULT_REMOTE_SCREENSHOT_HIDE
    payload["remote_screenshot_interval"] = DEFAULT_REMOTE_SCREENSHOT_INTERVAL
    payload["remote_cache_size_count"] = DEFAULT_REMOTE_CACHE_SIZE_COUNT
    payload["remote_cache_persist_enable"] = DEFAULT_REMOTE_CACHE_PERSIST_ENABLE
    payload["remote_cache_db_size_count"] = DEFAULT_REMOTE_CACHE_DB_SIZE_COUNT
    payload["remote_settle_frames"] = DEFAULT_REMOTE_SETTLE_FRAMES
    payload["remote_signature_algo"] = DEFAULT_REMOTE_SIGNATURE_ALGO
    payload["remote_auto_store_enable"] = DEFAULT_REMOTE_AUTO_STORE_ENABLE
    payload["remote_screenshot_aimer_count"] = DEFAULT_REMOTE_SCREENSHOT_AIMER_COUNT
    payload["remote_screenshot_diameterA"] = DEFAULT_REMOTE_SCREENSHOT_DIAMETER
    payload["remote_screenshot_diameterB"] = DEFAULT_REMOTE_SCREENSHOT_DIAMETER
    payload["max_concurrency"] = DEFAULT_MAX_CONCURRENCY
    payload["initial_concurrency"] = DEFAULT_INITIAL_CONCURRENCY
    payload["concurrency_increase_after"] = DEFAULT_CONCURRENCY_INCREASE_AFTER
    payload["latency_guard_seconds"] = DEFAULT_LATENCY_GUARD_SECONDS
    payload["circuit_break_threshold"] = DEFAULT_CIRCUIT_BREAK_THRESHOLD
    payload["retries"] = DEFAULT_RETRIES
    payload["include_tl_strings"] = DEFAULT_INCLUDE_TL_STRINGS
    payload["tl_langs"] = list(DEFAULT_TL_LANGS)
    payload["last_game_dir"] = DEFAULT_LAST_GAME_DIR
    payload["quick_menu_anchor_diameter"] = DEFAULT_QUICK_MENU_ANCHOR_DIAMETER
    payload["screenshot_api_concurrency"] = DEFAULT_SCREENSHOT_API_CONCURRENCY
    payload["display_hold_seconds"] = DEFAULT_DISPLAY_HOLD_SECONDS
    try:
        target.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    except OSError as exc:  # 目录只读等场景：不影响工具运行
        logger.warning("创建默认配置失败（%s）：%s", target, exc)
        return
    logger.info("首次运行：已创建默认配置 %s", target)


def _read_bool(raw: dict, key: str, default: bool) -> bool:
    """通用布尔字段校验：类型不对 → 回退默认值。"""
    value = raw.get(key, default)
    if not isinstance(value, bool):
        logger.warning("%s 不是布尔值（%r），回退默认 %s", key, value, default)
        return default
    return value


def _read_cache_size_kb(raw: dict) -> int:
    value = raw.get("translation_cache_size_kb", DEFAULT_TRANSLATION_CACHE_SIZE_KB)
    # 注意 bool 是 int 的子类，True/False 不算合法数字
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        logger.warning(
            "translation_cache_size_kb 不是数字（%r），回退默认 %d",
            value,
            DEFAULT_TRANSLATION_CACHE_SIZE_KB,
        )
        return DEFAULT_TRANSLATION_CACHE_SIZE_KB
    if value <= 0:
        logger.warning(
            "translation_cache_size_kb 非正数（%r），回退默认 %d",
            value,
            DEFAULT_TRANSLATION_CACHE_SIZE_KB,
        )
        return DEFAULT_TRANSLATION_CACHE_SIZE_KB
    return int(value)


def _read_str(raw: dict, key: str, default: str, allow_empty: bool = True) -> str:
    """通用字符串字段校验：类型不对或（不允许空时）空串 → 回退默认值。"""
    value = raw.get(key, default)
    if not isinstance(value, str):
        logger.warning("%s 不是字符串（%r），回退默认值", key, value)
        return default
    if not allow_empty and not value.strip():
        logger.warning("%s 为空字符串，回退默认值 %r", key, default)
        return default
    return value


def _read_positive_int(raw: dict, key: str, default: int, minimum: int) -> int:
    """通用正整数字段校验：类型不对或低于下限 → 回退默认值。"""
    value = raw.get(key, default)
    # 注意 bool 是 int 的子类，True/False 不算合法数字
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
        logger.warning("%s 不是整数（%r），回退默认 %d", key, value, default)
        return default
    if int(value) < minimum:
        logger.warning("%s 低于下限 %d（%r），回退默认 %d", key, minimum, value, default)
        return default
    return int(value)


def _read_non_negative_int(raw: dict, key: str, default: int) -> int:
    """通用非负整数字段校验（间距类配置允许 0）：类型不对或为负 → 回退默认值。"""
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
        logger.warning("%s 不是整数（%r），回退默认 %d", key, value, default)
        return default
    if int(value) < 0:
        logger.warning("%s 为负数（%r），回退默认 %d", key, value, default)
        return default
    return int(value)


def _read_positive_float(raw: dict, key: str, default: float, minimum: float) -> float:
    """通用正数字段校验（行距类配置）：类型不对或低于下限 → 回退默认值。"""
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        logger.warning("%s 不是数字（%r），回退默认 %s", key, value, default)
        return default
    if value < minimum:
        logger.warning("%s 低于下限 %s（%r），回退默认 %s", key, minimum, value, default)
        return default
    return float(value)


def _read_int_in_range(raw: dict, key: str, default: int, minimum: int, maximum: int) -> int:
    """带上下限的整数字段校验（预构建并发参数）：类型不对或越界 → 回退默认。"""
    value = raw.get(key, default)
    # 注意 bool 是 int 的子类，True/False 不算合法数字
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
        logger.warning("%s 不是整数（%r），回退默认 %d", key, value, default)
        return default
    if not minimum <= int(value) <= maximum:
        logger.warning("%s 超出 %d..%d（%r），回退默认 %d", key, minimum, maximum, value, default)
        return default
    return int(value)


def _read_float_in_range(
    raw: dict, key: str, default: float, minimum: float, maximum: float
) -> float:
    """带上下限的浮点字段校验：类型不对或越界 → 回退默认值。"""
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        logger.warning("%s 不是数字（%r），回退默认 %s", key, value, default)
        return default
    if not minimum <= float(value) <= maximum:
        logger.warning("%s 超出 %s..%s（%r），回退默认 %s", key, minimum, maximum, value, default)
        return default
    return float(value)


def _read_tl_langs(raw: dict) -> tuple[str, ...]:
    """预构建 tl 语言过滤列表校验：非列表回退空元组（= 全部语言）。"""
    value = raw.get("tl_langs", list(DEFAULT_TL_LANGS))
    if not isinstance(value, list):
        logger.warning("tl_langs 不是列表（%r），回退默认空列表（全部语言）", value)
        return DEFAULT_TL_LANGS
    return tuple(str(item) for item in value if isinstance(item, str) and item.strip())


def _read_fullscreen_mode(raw: dict) -> str:
    """视频剪辑全屏渲染路径校验（仅 sdl/qt）：非法值回退 qt（attach 保底）。"""
    value = raw.get("fullscreen_mode", DEFAULT_FULLSCREEN_MODE)
    if not isinstance(value, str):
        logger.warning(
            "fullscreen_mode 不是字符串（%r），回退默认 %r", value, DEFAULT_FULLSCREEN_MODE
        )
        return DEFAULT_FULLSCREEN_MODE
    mode = value.strip().lower()
    if mode not in ("sdl", "qt"):
        logger.warning("fullscreen_mode 非法值 %r，回退 qt（attach 保底）", value)
        return "qt"
    return mode


def _read_signature_algo(raw: dict) -> int:
    """画面签名算法校验(仅 1/2):非法值回退 1(精确哈希)并记警告。

    兼容整数、整值浮点(2.0)与字符串数字("1"/"2"——与 translate_window_style
    同一口径);bool 与其他值一律非法(运行期 scheme 工厂再做双保险校验)。"""
    value = raw.get("remote_signature_algo", DEFAULT_REMOTE_SIGNATURE_ALGO)
    if isinstance(value, bool):
        num = None
    else:
        try:
            num = float(value)
        except (TypeError, ValueError):
            num = None
    legal = (
        num is not None
        and int(num) == num
        and int(num) in (SIGNATURE_ALGO_EXACT, SIGNATURE_ALGO_PERCEPTUAL)
    )
    if not legal:
        logger.warning(
            "remote_signature_algo 非法(%r,仅支持 1=精确哈希/2=感知签名),回退默认 %d(精确哈希)",
            value,
            DEFAULT_REMOTE_SIGNATURE_ALGO,
        )
        return DEFAULT_REMOTE_SIGNATURE_ALGO
    return int(num)


def _read_window_style(raw: dict) -> int:
    """窗口样式字段校验（仅 1/2）：类型不对或取值非法 → 回退默认 1。

    兼容整数、整值浮点（2.0）与字符串数字（"1"/"2"/"2.0"——设置窗口
    枚举控件以字符串形式落盘的历史形态，实测写 "2" 曾被误判非法回退 1，
    导致样式 2 永远无法生效）；bool 与其他值一律非法。"""
    value = raw.get("translate_window_style", DEFAULT_TRANSLATE_WINDOW_STYLE)
    # bool 是 int 子类，True/False 不算合法数字；其余统一转数值后判定
    # （int/float 直接可用，字符串经 float() 解析——容忍前后空白与小数形态）
    if isinstance(value, bool):
        num = None
    else:
        try:
            num = float(value)
        except (TypeError, ValueError):
            num = None
    try:
        legal = num is not None and int(num) == num and int(num) in (1, 2)
    except (OverflowError, ValueError):  # inf/nan 等无法转 int 的浮点特例
        legal = False
    if not legal:
        logger.warning(
            "translate_window_style 非法（%r，仅支持 1/2），回退默认 %d",
            value,
            DEFAULT_TRANSLATE_WINDOW_STYLE,
        )
        return DEFAULT_TRANSLATE_WINDOW_STYLE
    return int(num)


def _read_color(raw: dict, key: str, default: str) -> str:
    """十六进制颜色字段校验（#RGB/#RRGGBB）：类型不对或格式非法 → 回退默认值。"""
    value = raw.get(key, default)
    if not isinstance(value, str):
        logger.warning("%s 不是字符串（%r），回退默认颜色 %r", key, value, default)
        return default
    color = value.strip()
    if COLOR_HEX_PATTERN.match(color) is None:
        logger.warning(
            "%s 不是合法颜色值（%r，需 #RGB/#RRGGBB 十六进制），回退默认 %r",
            key,
            value,
            default,
        )
        return default
    return color


def _read_percent(raw: dict, key: str, default: int) -> int:
    """百分数字段校验（1..100）：类型不对或越界 → 回退默认值。"""
    value = raw.get(key, default)
    # 注意 bool 是 int 的子类，True/False 不算合法数字
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
        logger.warning("%s 不是整数（%r），回退默认 %d", key, value, default)
        return default
    if not 1 <= int(value) <= 100:
        logger.warning("%s 超出 1..100（%r），回退默认 %d", key, value, default)
        return default
    return int(value)


def _read_api_timeout(raw: dict) -> float:
    value = raw.get("api_timeout", DEFAULT_API_TIMEOUT)
    # 注意 bool 是 int 的子类，True/False 不算合法数字
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        logger.warning("api_timeout 不是数字（%r），回退默认 %.1f", value, DEFAULT_API_TIMEOUT)
        return DEFAULT_API_TIMEOUT
    if value <= 0:
        logger.warning("api_timeout 非正数（%r），回退默认 %.1f", value, DEFAULT_API_TIMEOUT)
        return DEFAULT_API_TIMEOUT
    return float(value)


def _read_interval(raw: dict) -> float:
    value = raw.get("auto_translate_interval", DEFAULT_AUTO_TRANSLATE_INTERVAL)
    # 注意 bool 是 int 的子类，True/False 不算合法数字
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        logger.warning(
            "auto_translate_interval 不是数字（%r），回退默认 %.1f",
            value,
            DEFAULT_AUTO_TRANSLATE_INTERVAL,
        )
        return DEFAULT_AUTO_TRANSLATE_INTERVAL
    if value < MIN_AUTO_TRANSLATE_INTERVAL:
        logger.warning(
            "auto_translate_interval 过小（%r），回退默认 %.1f",
            value,
            DEFAULT_AUTO_TRANSLATE_INTERVAL,
        )
        return DEFAULT_AUTO_TRANSLATE_INTERVAL
    return float(value)


def _read_hotkey(raw: dict, key: str, default: str, allow_empty: bool = False) -> str:
    """快捷键字段校验：类型不对或（不允许空时）格式解析失败 → 回退默认值。

    ``allow_empty=True``（窗口键）时空串/空白 = 未绑定，原样返回空串且
    不报警；非空但无法解析的串仍沿用既有策略（回退默认值 + WARNING）。
    主开关键与锁鼠标逃脱键不允许空值（语义上必须可用）。
    """
    value = _read_str(raw, key, default)
    if allow_empty and not value.strip():
        return ""
    if parse_hotkey(value) is None:
        logger.warning("%s 不是合法快捷键（%r），回退默认值 %r", key, value, default)
        return default
    return value


def _read_hotkeys(raw: dict) -> tuple[str, ...]:
    """窗口快捷键组（1-12 依次对应 12 色）：逐项校验回退；空值 = 未绑定。"""
    return tuple(
        _read_hotkey(raw, f"hotkey_window_{index}", default, allow_empty=True)
        for index, default in enumerate(DEFAULT_HOTKEY_WINDOWS, start=1)
    )


def load_config(path: Path | None = None) -> AppConfig:
    """读取配置；文件不存在时创建默认值。任何异常都回退默认值并记日志。"""
    target = Path(path) if path is not None else default_path()
    if not target.is_file():
        _write_defaults(target)
        return AppConfig()

    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("读取配置失败（%s），回退默认值：%s", target, exc)
        return AppConfig()
    if not isinstance(raw, dict):
        logger.warning("配置文件顶层不是对象（%s），回退默认值", target)
        return AppConfig()

    stream_width = _read_positive_int(
        raw, "stream_window_width", DEFAULT_STREAM_WINDOW_WIDTH, MIN_STREAM_WINDOW_WIDTH
    )
    stream_height = _read_positive_int(
        raw, "stream_window_height", DEFAULT_STREAM_WINDOW_HEIGHT, MIN_STREAM_WINDOW_HEIGHT
    )

    app_config = AppConfig(
        auto_translate=_read_bool(raw, "auto_translate", DEFAULT_AUTO_TRANSLATE),
        auto_translate_interval=_read_interval(raw),
        show_original_text=_read_bool(raw, "show_original_text", DEFAULT_SHOW_ORIGINAL_TEXT),
        translation_cache_size_kb=_read_cache_size_kb(raw),
        api_base_url=_read_str(raw, "api_base_url", DEFAULT_BASE_URL, allow_empty=False),
        api_timeout=_read_api_timeout(raw),
        system_prompt=_read_str(raw, "system_prompt", DEFAULT_SYSTEM_PROMPT),
        model=_read_str(raw, "model", DEFAULT_MODEL),
        api_key=_read_str(raw, "api_key", DEFAULT_API_KEY),
        api_base_url_chat=_read_str(raw, "api_base_url_chat", DEFAULT_API_BASE_URL_CHAT),
        model_chat=_read_str(raw, "model_chat", DEFAULT_MODEL_CHAT),
        api_key_chat=_read_str(raw, "api_key_chat", DEFAULT_API_KEY_CHAT),
        enable_thinking=_read_bool(raw, "enable_thinking", DEFAULT_ENABLE_THINKING),
        reasoning_effort=_read_str(raw, "reasoning_effort", DEFAULT_REASONING_EFFORT),
        stream_window_width=stream_width,
        stream_window_height=stream_height,
        stream_window_font_size=_read_positive_int(
            raw, "stream_window_font_size", DEFAULT_STREAM_WINDOW_FONT_SIZE, MIN_STREAM_FONT_SIZE
        ),
        stream_window_line_spacing=_read_positive_float(
            raw,
            "stream_window_line_spacing",
            DEFAULT_STREAM_WINDOW_LINE_SPACING,
            MIN_STREAM_LINE_SPACING,
        ),
        stream_window_title_font_size=_read_positive_int(
            raw,
            "stream_window_title_font_size",
            DEFAULT_STREAM_WINDOW_TITLE_FONT_SIZE,
            MIN_STREAM_FONT_SIZE,
        ),
        stream_window_title_gap=_read_non_negative_int(
            raw, "stream_window_title_gap", DEFAULT_STREAM_WINDOW_TITLE_GAP
        ),
        translate_window_style=_read_window_style(raw),
        body_fill_color=_read_color(raw, "body_fill_color", DEFAULT_BODY_FILL_COLOR),
        choice_log_window_width=_read_positive_int(
            raw,
            "choice_log_window_width",
            DEFAULT_CHOICE_LOG_WINDOW_WIDTH,
            MIN_CHOICE_LOG_WINDOW_WIDTH,
        ),
        choice_log_window_height=_read_positive_int(
            raw,
            "choice_log_window_height",
            DEFAULT_CHOICE_LOG_WINDOW_HEIGHT,
            MIN_CHOICE_LOG_WINDOW_HEIGHT,
        ),
        # 对话窗尺寸缺省（键不存在或类型非法）时回退流式正文窗的配置值（需求）
        chat_window_width=_read_positive_int(
            raw, "chat_window_width", stream_width, MIN_STREAM_WINDOW_WIDTH
        ),
        chat_window_height=_read_positive_int(
            raw, "chat_window_height", stream_height, MIN_STREAM_WINDOW_HEIGHT
        ),
        screenshot_compress_percent=_read_percent(
            raw, "screenshot_compress_percent", DEFAULT_SCREENSHOT_COMPRESS_PERCENT
        ),
        api_base_url_vision=_read_str(raw, "api_base_url_vision", DEFAULT_API_BASE_URL_VISION),
        model_vision=_read_str(raw, "model_vision", DEFAULT_MODEL_VISION),
        api_key_vision=_read_str(raw, "api_key_vision", DEFAULT_API_KEY_VISION),
        screenshot_prompt=_read_str(
            raw, "screenshot_prompt", DEFAULT_SCREENSHOT_PROMPT, allow_empty=False
        ),
        screenshot_retry_prompt=_read_str(
            raw, "screenshot_retry_prompt", DEFAULT_SCREENSHOT_RETRY_PROMPT, allow_empty=False
        ),
        screenshot_verify_translation=_read_bool(
            raw, "screenshot_verify_translation", DEFAULT_SCREENSHOT_VERIFY_TRANSLATION
        ),
        api_base_url_asr=_read_str(
            raw, "api_base_url_asr", DEFAULT_API_BASE_URL_ASR, allow_empty=False
        ),
        model_asr=_read_str(raw, "model_asr", DEFAULT_MODEL_ASR, allow_empty=False),
        api_key_asr=_read_str(raw, "api_key_asr", DEFAULT_API_KEY_ASR),
        api_base_url_asr_rt=_read_str(raw, "api_base_url_asr_rt", DEFAULT_API_BASE_URL_ASR_RT),
        model_asr_rt=_read_str(raw, "model_asr_rt", DEFAULT_MODEL_ASR_RT, allow_empty=False),
        api_key_asr_rt=_read_str(raw, "api_key_asr_rt", DEFAULT_API_KEY_ASR_RT),
        fullscreen_mode=_read_fullscreen_mode(raw),
        subtitle_system_prompt=_read_str(
            raw, "subtitle_system_prompt", DEFAULT_SUBTITLE_SYSTEM_PROMPT, allow_empty=False
        ),
        subtitle_max_line_chars=_read_int_in_range(
            raw,
            "subtitle_max_line_chars",
            DEFAULT_SUBTITLE_MAX_LINE_CHARS,
            MIN_SUBTITLE_MAX_LINE_CHARS,
            MAX_SUBTITLE_MAX_LINE_CHARS,
        ),
        recording_duration=_read_positive_int(
            raw, "recording_duration", DEFAULT_RECORDING_DURATION, MIN_RECORDING_DURATION
        ),
        hotkey_main=_read_hotkey(raw, "hotkey_main", DEFAULT_HOTKEY_MAIN),
        hotkey_windows=_read_hotkeys(raw),
        hotkey_mouse_escape=_read_hotkey(raw, "hotkey_mouse_escape", DEFAULT_HOTKEY_MOUSE_ESCAPE),
        remote_screenshot_enable=_read_bool(
            raw, "remote_screenshot_enable", DEFAULT_REMOTE_SCREENSHOT_ENABLE
        ),
        remote_screenshot_hide=_read_bool(
            raw, "remote_screenshot_hide", DEFAULT_REMOTE_SCREENSHOT_HIDE
        ),
        remote_screenshot_interval=_read_positive_float(
            raw,
            "remote_screenshot_interval",
            DEFAULT_REMOTE_SCREENSHOT_INTERVAL,
            MIN_REMOTE_SCREENSHOT_INTERVAL,
        ),
        remote_cache_size_count=_read_positive_int(
            raw,
            "remote_cache_size_count",
            DEFAULT_REMOTE_CACHE_SIZE_COUNT,
            MIN_REMOTE_CACHE_SIZE_COUNT,
        ),
        remote_cache_persist_enable=_read_bool(
            raw, "remote_cache_persist_enable", DEFAULT_REMOTE_CACHE_PERSIST_ENABLE
        ),
        remote_cache_db_size_count=_read_positive_int(
            raw,
            "remote_cache_db_size_count",
            DEFAULT_REMOTE_CACHE_DB_SIZE_COUNT,
            MIN_REMOTE_CACHE_DB_SIZE_COUNT,
        ),
        remote_settle_frames=_read_positive_int(
            raw,
            "remote_settle_frames",
            DEFAULT_REMOTE_SETTLE_FRAMES,
            MIN_REMOTE_SETTLE_FRAMES,
        ),
        remote_signature_algo=_read_signature_algo(raw),
        remote_auto_store_enable=_read_bool(
            raw, "remote_auto_store_enable", DEFAULT_REMOTE_AUTO_STORE_ENABLE
        ),
        remote_screenshot_aimer_count=_read_int_in_range(
            raw,
            "remote_screenshot_aimer_count",
            DEFAULT_REMOTE_SCREENSHOT_AIMER_COUNT,
            MIN_REMOTE_SCREENSHOT_AIMER_COUNT,
            _max_aimer_count(),
        ),
        remote_screenshot_diameter_a=_read_positive_int(
            raw,
            "remote_screenshot_diameterA",
            DEFAULT_REMOTE_SCREENSHOT_DIAMETER,
            MIN_REMOTE_SCREENSHOT_DIAMETER,
        ),
        remote_screenshot_diameter_b=_read_positive_int(
            raw,
            "remote_screenshot_diameterB",
            DEFAULT_REMOTE_SCREENSHOT_DIAMETER,
            MIN_REMOTE_SCREENSHOT_DIAMETER,
        ),
        max_concurrency=_read_int_in_range(
            raw, "max_concurrency", DEFAULT_MAX_CONCURRENCY, 1, MAX_CONCURRENCY_LIMIT
        ),
        initial_concurrency=_read_int_in_range(
            raw, "initial_concurrency", DEFAULT_INITIAL_CONCURRENCY, 1, MAX_CONCURRENCY_LIMIT
        ),
        concurrency_increase_after=_read_int_in_range(
            raw,
            "concurrency_increase_after",
            DEFAULT_CONCURRENCY_INCREASE_AFTER,
            1,
            1000,
        ),
        latency_guard_seconds=_read_positive_float(
            raw,
            "latency_guard_seconds",
            DEFAULT_LATENCY_GUARD_SECONDS,
            1.0,
        ),
        circuit_break_threshold=_read_int_in_range(
            raw, "circuit_break_threshold", DEFAULT_CIRCUIT_BREAK_THRESHOLD, 1, 100
        ),
        retries=_read_int_in_range(raw, "retries", DEFAULT_RETRIES, 0, MAX_RETRIES_LIMIT),
        include_tl_strings=_read_bool(raw, "include_tl_strings", DEFAULT_INCLUDE_TL_STRINGS),
        tl_langs=_read_tl_langs(raw),
        last_game_dir=_read_str(raw, "last_game_dir", DEFAULT_LAST_GAME_DIR),
        quick_menu_anchor_diameter=_read_positive_int(
            raw,
            "quick_menu_anchor_diameter",
            DEFAULT_QUICK_MENU_ANCHOR_DIAMETER,
            MIN_QUICK_MENU_ANCHOR_DIAMETER,
        ),
        screenshot_api_concurrency=_read_int_in_range(
            raw,
            "screenshot_api_concurrency",
            DEFAULT_SCREENSHOT_API_CONCURRENCY,
            MIN_SCREENSHOT_API_CONCURRENCY,
            MAX_SCREENSHOT_API_CONCURRENCY,
        ),
        display_hold_seconds=_read_float_in_range(
            raw,
            "display_hold_seconds",
            DEFAULT_DISPLAY_HOLD_SECONDS,
            MIN_DISPLAY_HOLD_SECONDS,
            MAX_DISPLAY_HOLD_SECONDS,
        ),
    )
    logger.info(
        "配置已加载：auto_translate=%s，interval=%.1fs，show_original_text=%s，"
        "cache_size=%dKB，api_base_url=%s，api_timeout=%.1fs，model=%s，"
        "system_prompt=%d 字，api_key=%s，enable_thinking=%s，reasoning_effort=%r，"
        "stream_window（size=%dx%d，font=%d，spacing=%.2f，title_font=%d，gap=%d，style=%d，fill=%s），"
        "chat_window（size=%dx%d），"
        "chat（base_url=%s，model=%s，api_key=%s），"
        "screenshot（compress=%d%%），"
        "vision（base_url=%s，model=%s，api_key=%s），"
        "asr（base_url=%s，model=%s，api_key=%s），"
        "asr_rt（base_url=%s，model=%s，api_key=%s），"
        "recording_duration=%ds（%s），"
        "hotkeys（main=%r，windows=%r，mouse_escape=%r），"
        "remote_screenshot（enable=%s，hide=%s，interval=%.2fs，cache_count=%d，persist=%s，db_size=%d，settle=%d，algo=%d，store=%s，aimers=%d，diameterA=%d，diameterB=%d），"
        "prebuild（max=%d，initial=%d，increase_after=%d，latency_guard=%.1fs，"
        "circuit_break=%d，retries=%d，include_tl=%s，tl_langs=%s），"
        "last_game_dir=%s，"
        "anchor_diameter=%d，"
        "foreground_api（screenshot_concurrency=%d，display_hold=%.2fs）",
        app_config.auto_translate,
        app_config.auto_translate_interval,
        app_config.show_original_text,
        app_config.translation_cache_size_kb,
        app_config.api_base_url,
        app_config.api_timeout,
        app_config.model or "<自动取 /v1/models 第一个>",
        len(app_config.system_prompt),
        "已设置" if app_config.api_key else "未设置",
        app_config.enable_thinking,
        app_config.reasoning_effort,
        app_config.stream_window_width,
        app_config.stream_window_height,
        app_config.stream_window_font_size,
        app_config.stream_window_line_spacing,
        app_config.stream_window_title_font_size,
        app_config.stream_window_title_gap,
        app_config.translate_window_style,
        app_config.body_fill_color,
        app_config.chat_window_width,
        app_config.chat_window_height,
        app_config.api_base_url_chat or "<跟随主链路>",
        app_config.model_chat or "<跟随主链路>",
        "已设置" if app_config.api_key_chat else "未设置",
        app_config.screenshot_compress_percent,
        app_config.api_base_url_vision or "<跟随主链路>",
        app_config.model_vision or "<自动发现>",
        "已设置" if app_config.api_key_vision else "未设置",
        app_config.api_base_url_asr or "<跟随主链路>",
        app_config.model_asr or "<跟随主链路>",
        "已设置" if app_config.api_key_asr else "未设置",
        app_config.api_base_url_asr_rt or "<未配置>",
        app_config.model_asr_rt or "<未配置>",
        "已设置" if app_config.api_key_asr_rt else "未设置",
        app_config.recording_duration,
        target,
        app_config.hotkey_main,
        app_config.hotkey_windows,
        app_config.hotkey_mouse_escape,
        app_config.remote_screenshot_enable,
        app_config.remote_screenshot_hide,
        app_config.remote_screenshot_interval,
        app_config.remote_cache_size_count,
        app_config.remote_cache_persist_enable,
        app_config.remote_cache_db_size_count,
        app_config.remote_settle_frames,
        app_config.remote_signature_algo,
        app_config.remote_auto_store_enable,
        app_config.remote_screenshot_aimer_count,
        app_config.remote_screenshot_diameter_a,
        app_config.remote_screenshot_diameter_b,
        app_config.max_concurrency,
        app_config.initial_concurrency,
        app_config.concurrency_increase_after,
        app_config.latency_guard_seconds,
        app_config.circuit_break_threshold,
        app_config.retries,
        app_config.include_tl_strings,
        list(app_config.tl_langs) or "<全部>",
        app_config.last_game_dir or "<无>",
        app_config.quick_menu_anchor_diameter,
        app_config.screenshot_api_concurrency,
        app_config.display_hold_seconds,
    )
    return app_config
