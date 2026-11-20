"""命令行入口与主流程编排。

职责边界：这个模块只做"串起来"和"收拾干净"两件事 ——
- 参数解析、日志初始化、DPI 感知、目标选择（``--pid`` / 图形选择窗 / 命令行菜单）；
- 组装 IPC 通道 → 注入 agent → 驱动悬浮窗 → 退出时逆序清理。

清理顺序是刻意的：先让游戏端卸载代理（停止产生新消息），再停接收端，最后销毁界面
并释放远程内存。任何一步失败都只记日志不中断后续步骤，保证"退出时不会把游戏搞崩、
也不会留下悬挂的线程与句柄"。
"""

from __future__ import annotations

import argparse
import atexit
import os
import secrets
import signal
import sys
import threading
import time
from pathlib import Path

import psutil

from . import config, discovery, launch_mode, logs, picker, win32api
from .discovery import Candidate
from .injector import InjectionError, Injector
from .ipc import DialogueLink, PeerState
from .logs import get_logger, log_from_game

# 顶层导入：PyQt6 是悬浮窗的硬依赖，缺失时启动即报清晰 ImportError
from .stream_window import DOCK_CHOICES, StreamOverlayWindow

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_INTERRUPTED = 130

EPILOG = """\
示例：
  uv run renpy-overlay --list                      # 只列出候选进程
  uv run renpy-overlay                             # 弹出选择窗，选好后注入
  uv run renpy-overlay --pid 12345                 # 直接注入指定 PID
  uv run renpy-overlay --pid 12345 --no-overlay    # 只注入，对话打印到控制台
  uv run renpy-overlay --pid 12345 --status        # 查询游戏内代理状态
  uv run renpy-overlay --pid 12345 --unload        # 卸载游戏内代理

悬浮窗操作（鼠标可直接交互）：
  快捷菜单    独立圆形锚点（设置图标）：锁定态单击打开/关闭快捷菜单；双击切换
              锁定/解锁，解锁态按住拖动移动锚点（位置与锁定状态随 layout.json 记忆）
  拖动窗口    按住标题或正文任一窗口拖动，两窗整体联动，松开后位置锁定
  双击锁定    双击锁定 / 解锁位置；锁定后不再响应拖动，位置固定不被跟随拉回
  单击翻译    锁定状态下单击，把对话原文发给 OpenAI 兼容服务翻译成中文，
              译文经 SSE 流式接口逐块流入正文窗
  自动翻译    config.json 开启（auto_translate: true）后，锁定状态按间隔自动翻译最新对话；
              标题窗「切换翻译模式」图标可运行时切换单击/自动翻译（仅内存，不写回配置）
  显示原文    config.json 的 show_original_text（默认 false）控制正文区是否随对话显示原文
  缓存大小    config.json 的 translation_cache_size_kb（默认 512KB）控制内存缓存上限
  API 配置    config.json 的 api_base_url / api_timeout / model / system_prompt / api_key / enable_thinking / reasoning_effort
  提示词配置  config.json 的 screenshot_prompt / screenshot_retry_prompt /
              screenshot_verify_translation / subtitle_system_prompt /
              subtitle_max_line_chars（可自定义目标语种与风格；目标非中文时
              请关闭截图译文校验，字幕行宽同步调大）
  拖拽滚动    锁定状态下按住正文文字上下滑动即可滚动文本：偏离按下点 12px
              内防抖不滚动，慢速每秒 1 格滚轮，超过 120px 提速 5 倍
  查看全文    窗口只显示最新一条对话；输出过程固定显示第一行，滚轮可回看当前
              对话全文，滚回顶部恢复固定显示
  分支选项    注入代理同时捕获剧情分支选项（menu choice）：出现时正文显示编号选项，
              选择后提示玩家所选；控制台模式下同步打印
  流式窗样式  config.json 的 stream_window_width/height（默认 1000x200，正文窗尺寸）/
              stream_window_font_size（默认 18）/ stream_window_line_spacing（默认 1.15）/
              stream_window_title_font_size（默认 12）/ stream_window_title_gap（默认 2）/
              display_hold_seconds（上屏最短停留秒数，默认 1.2；0=几乎立即替换）
  截图翻译    快捷菜单（锚点圆形按钮）：创建截图窗口（最多 12 个，边框按
              红/红橙/橙/橙黄/黄/黄绿/绿/蓝绿/蓝/蓝紫/紫/紫红 12 色依次分配）、
              销毁截图窗口（堆栈式，优先最新）、
              查看截图历史（浏览 screenshot.db，中垂线选中缩略图看译文与原图）。
              双击锁定截图窗后单击即截取该区域并发 vision 模型识别翻译
              （始终走 API 不查缓存；成功显示在正文窗并存入 screenshot.db）。
              快捷键模式下窗口键覆盖 1-12 槽位：hotkey_window_1..12 默认依次为
              "1".."8" 与空串（9-12 未绑定），可手改为任意合法快捷键；空值 =
              未绑定（该窗口不可用快捷键触发，注册阶段安全跳过）
  截图配置    config.json 的 screenshot_compress_percent（发送 API 前等比压缩
              百分比，默认 10）/ screenshot_api_concurrency（批量截图并发上限，
              默认 3，1=串行；遥控批量与自动化多瞄准器共用）/ model_vision（视觉识图模型，与文本模型独立，
              空则自动发现首个可用模型，需 vision 多模态能力）/
              remote_cache_persist_enable（遥控器自动化持久化缓存开关，默认
              false；开启后自动化截图翻译跨会话两级命中——内存优先、数据库
              兜底；命中直接上屏不发 API 也不入历史；命中判据按
              remote_signature_algo 分派——精确哈希为像素全等、感知签名为
              零超阈格，宁漏命中不误命中）/
              remote_auto_store_enable（自动化截图成功后原图/缩略图是否
              写入 game_screenshot，默认 false 不入库：持久化缓存命中已可
              免 API，签名缓存写入与译文上屏不受影响；每次收尾现取，热重
              载即时生效）/
              remote_cache_db_size_count（持久化缓存条数上限，默认 40000；
              可手改任意 ≥1，无硬上限，过大有体积与扫描开销；超限时按冷端
              随机水位淘汰避免重玩旧章节整段未命中）/
              remote_settle_frames（稳定窗口帧数，默认 3：判变通过后连续 N
              帧画面不变才提交翻译，过滤打字机逐字输出的半句中间态；
              N=1 退化为判变即提交）/
              remote_signature_algo（画面签名算法，默认 1：1=精确哈希——
              原始像素 SHA-256，仅像素完全一致判同；2=感知签名——32x16
              灰度网格阈值相似，容忍轻微噪点。启动时读取一次构造期注入，
              修改需重启；非法值回退 1 并记警告；两算法持久化缓存按签名
              长度隔离互不误命中，切换后旧行无害残留随水位淘汰）/
              remote_screenshot_aimer_count（遥控截图瞄准器数量，默认 1，
              上限 12 = 可创建的截图区域窗口数；每个瞄准器各自装填一个不同
              截图区域，同一区域先到先得、后到保持圆形并记日志；A 单击按
              截图区域创建序、以 screenshot_api_concurrency（默认 3，1=串行）
              为并发上限翻译，全部返回后汇总上屏——行首为各区域边框色的
              色块，色块后空格衔接该区域译文，逐区域占行；单个区域失败不
              影响其余区域，错误文案/「无文本」占位显示；数量为 1 时行为与
              原有单瞄准器完全一致。构造期注入，修改需重启）
  听歌识曲    快捷菜单：录制 recording_duration（默认 8）
              秒系统音频交 Shazam 识别；标题窗显示录制倒计时（建议关闭游戏音效
              提升识别率）/录制失败/识曲中/成功/失败，成功时正文窗显示歌名与
              艺术家；识曲域内单飞（在途时点击被忽略），但不再被翻译/截图/
              对话阻塞；双击可打断录制与识曲
  识曲历史    快捷菜单「查看识曲历史」：四列表格浏览 game_song.db（曲名/
              艺术家/游戏场景/备注），支持查找（部分文字匹配、不区分大小写、
              高亮匹配行，与翻译/语音识别历史同口径）、Ctrl+C 复制、删除
              选中行；游戏场景与备注可编辑，回车写入数据库
  视频录制    快捷菜单「录制视频」开关式录制全屏（含系统音频）保存为 mp4：
              renpy_overlay_cache/video/yyyyMMdd-hhmmss.mp4（自动建目录）；录制中
              菜单项显示「录制视频 mm:ss」；开始/每 10 分钟/结束提示走标题窗。
              录制/合并由程序内置 PyAV（进程内 FFmpeg）完成，无需自备 ffmpeg.exe；
              PyAV 缺失时视频录制降级提示，无录音库时降级仅视频。与翻译/识曲
              互不相干（不占功能域通道）
  视频剪辑    快捷菜单「视频剪辑」：剪辑主窗口（三区布局：资源窗口 |
              视频播放器 | 日志窗口；下部快捷按钮行 → 时间轴 → 声波图）。
              资源面板导入视频/文件夹（双击载入，默认打开 video 目录）；
              快捷键（窗口激活时生效）：space 暂停/播放、←/→ 步退/步进
              1 秒、Ctrl+←/→ 步进 1 帧（长按 2 秒后 0.5 秒间隔连发）、
              x 分割 / Del 删除 / c 合并 / Ctrl+z 退回 / f 标记切片。
              「制作字幕」：逐切片截取音轨转 16k wav 发 ASR 模型转写 +
              按系统提示词翻译（默认中文），生成双语 ASS 字幕（与视频同名，
              制作中再次点击停止）；制作期间占用剪辑域局部槽，不阻塞前台
              翻译/截图/对话/识曲。「加载字幕」解析同名 ASS
              映射为切片标记。「语音识别」（加载字幕之后）：取波形图上
              播放指针所在切片，一次解码同时产出送 ASR 的 16k 单声道 s16
              WAV（仅内存）与归档用源采样率/声道/pcm_f32le WAV；经 ASR
              三键回退链转写 + 按系统提示词翻译，仅识别/翻译成功后才把
              归档 f32 WAV/原文/译文写入 asr.db（API 失败/空结果不落库；
              无切片标记时按钮置灰；指针不在切片内仅日志提示）；期间占用
              剪辑域局部槽，进度与结果写入日志区域。「应用」：按当前播放序列
              导出（重编码帧精确
              CRF 可调 / 关键帧吸附无损流拷贝二选一，导出前预估大小、
              可中断）。「全屏」按钮进入 SDL 独立全屏窗口（Esc 退出，
              悬浮面板控制播放）。PyAV/SDL2 缺失时降级提示；日志区域为
              内部进度通道（导出/字幕/载入等任务进度与状态显式上报，
              默认简洁模式恒可见，「调试」按钮切换诊断通道显示）
  ASR 配置    config.json 的 api_base_url_asr / model_asr / api_key_asr（三键排在
              视觉三键之后）：ASR 仅支持阿里云 DashScope compatible-mode 端点；
              基址/模型固定为 DashScope 默认值
              （https://dashscope.aliyuncs.com/compatible-mode/v1 /
              qwen3-asr-flash，缺键/空串自动回退，不回退主链路）；
              api_key_asr 空值回退主链路 api_key（入口提示非 DashScope
              Key 会 401）。转写请求为 chat/completions + input_audio。
              *-streaming / *-realtime / *-message 仅支持 WebSocket，
              *-filetrans 仅异步，误填会在请求前被预检拦截并在日志区域
              提示（HTTP 400 url error 的常见原因）。实时识别三键
              api_base_url_asr_rt / model_asr_rt / api_key_asr_rt
              紧随其后：基址/密钥不回退其它链路（留空即不可用），模型固定为
              qwen-audio-3.0-asr-flash-streaming（缺键/空串回退），一键字幕
              同样复用这三键
  语音识别历史 快捷菜单「查看语音识别历史」：自上而下为查找行（部分文字
              匹配、不区分大小写，时长/语音文本/译文三列参与，上一个/下一个
              循环跳转并整行高亮）、音量控制条（拖拽/滚轮调节，所有条目共用
              同一音量，每次打开重置为静音）、四列表格浏览 asr.db（播放/停止、
              时长倒计时、语音文本、译文），点击播放/停止按钮播放音频（同时
              只播一条，播放中第二列每秒倒计时剩余时长）；新记录归档为源采样率/
              声道/pcm_f32le WAV（旧记录为 16k 单声道 s16；体积最坏约为其
              12 倍）；播放与视频剪辑共用同一音频链路（FFmpeg 重采样
              s16/48kHz/stereo + SDL2，线性音量；PyAV/SDL2 缺失时回退
              Qt Multimedia）；支持 Ctrl+C 同时复制原文与译文（制表符分隔）、
              删除选中行；「导出/全部导出」把音频原始字节写入与 asr.db 同级的
              asr/ 目录（文件名 <asr_id>.wav，按魔数定扩展名、不转码；
              重名跳过绝不覆盖，全部导出分片执行防冻结）
  实时语音识别 快捷菜单「实时语音识别: 关/开」（位于录制视频之下、听歌识曲
              之上，开关式纯后台功能）：开启后持续录制系统音频（扬声器环回）
              交 DashScope 实时流式模型识别，识别结果写入后台转写缓冲，
              不上屏、不占正文窗、不阻塞其他 API（翻译/截图/非实时语音识别/
              听歌识曲/AI 对话/预构建均可同时使用）；标题提示「实时语音识别中，
              识别结果转入后台」，关闭提示「实时语音识别已关闭」并保留已转写
              内容；识别结果不入 asr.db。开启失败（缺 dashscope 依赖/未配置/
              无环回设备/连接失败）回退为关并提示原因。需要配置 asr_rt 三键与
              DashScope 兼容端点；后续汇总功能可读取后台缓冲快照
  标题入口    仅注入成功后内嵌于标题窗标题文本右侧（跳过注入模式不注入）。
              「预构建翻译缓存」：扫描游戏目录 .rpy（含 .rpa 归档内）弹窗
              勾选后，后台逐条翻译缺失原文写入 translations.db；不进前台
              功能域通道，实时语音识别开启也不阻塞、可隐藏唤回/取消；
              运行时自动翻译直接命中预填条目。「定位翻译位置」：
              打开翻译历史窗口并定位最近一次缓存命中的记录，随后清空内存
              缓存——历史窗口内改译后下一次命中即时生效（译文可双击编辑，
              回车写库）
  恢复停靠    控制台输入 d；隐藏/显示输入 h；退出输入 q
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="renpy-overlay",
        description="向运行中的 Ren'Py 游戏进程注入对话采集代理，并在悬浮窗中实时显示对话。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=EPILOG,
    )
    target = parser.add_argument_group("目标选择")
    target.add_argument("--pid", type=int, help="直接指定目标进程 PID（跳过选择界面）")
    target.add_argument(
        "--data-dir",
        default=None,
        help="跳过注入模式：直接以指定数据目录运行（重启透传用，跳过选择界面）",
    )
    target.add_argument("--list", action="store_true", help="只列出候选进程后退出")
    target.add_argument("--all", action="store_true", help="列出全部进程（含低分候选）")
    target.add_argument("--no-gui", action="store_true", help="不使用图形选择窗，改走命令行菜单")
    target.add_argument("--unload", action="store_true", help="卸载目标进程内已注入的代理后退出")
    target.add_argument("--status", action="store_true", help="查询目标进程内代理的运行状态后退出")

    ui = parser.add_argument_group("悬浮窗")
    ui.add_argument("--no-overlay", action="store_true", help="不显示悬浮窗，只在控制台打印对话")
    ui.add_argument(
        "--dock", choices=DOCK_CHOICES, default="top-center", help="悬浮窗相对游戏窗口的停靠位置"
    )
    # 窗口尺寸与字号由 config.json 的 stream_window_* 决定，不提供命令行参数

    runtime = parser.add_argument_group("运行参数")
    runtime.add_argument(
        "--port", type=int, default=0, help="IPC 监听端口（默认由系统分配空闲端口）"
    )
    runtime.add_argument("--timeout", type=float, default=15.0, help="等待远程线程结束的秒数")
    runtime.add_argument(
        "--idle-exit",
        type=float,
        default=2.0,
        help="游戏进程消失后自动退出的等待秒数（默认 2.0；0 = 检测到退出立即关闭）",
    )
    runtime.add_argument("--poll-hz", type=float, default=7.0, help="游戏内兜底轮询频率")
    runtime.add_argument("--log-level", default="INFO", help="控制台日志级别")
    runtime.add_argument("--log-dir", default="logs", help="日志目录（nolog 版忽略）")
    runtime.add_argument("--log-file", default=None, help="指定日志文件路径（nolog 版忽略）")
    return parser


def _select_target(args: argparse.Namespace) -> Candidate | picker.SkipSelection | None:
    log = get_logger("cli")

    if args.pid:
        candidate = discovery.find_candidate(args.pid)
        if candidate is None:
            log.error("PID %s 不存在或无法访问。", args.pid)
            return None
        log.info("目标进程：%s", candidate.detail().replace("\n", " | "))
        return candidate

    candidates = discovery.enumerate_candidates(include_all=args.all)
    log.info(
        "共发现 %d 个候选进程（%d 个已确认加载 Python 运行时）",
        len(candidates),
        sum(1 for item in candidates if item.is_renpy),
    )
    chosen = picker.choose_target(
        candidates,
        refresh=lambda: discovery.enumerate_candidates(include_all=args.all),
        use_gui=not args.no_gui,
    )
    if isinstance(chosen, picker.SkipSelection):
        log.info("跳过注入：已选择数据目录 %s", chosen.path)
        return chosen
    if chosen is None:
        log.info("已取消选择。")
        return None
    log.info("已选择 PID=%d（%s）", chosen.pid, chosen.name)
    if not chosen.python_dll:
        log.warning(
            "该进程内未检测到 Python 运行库，注入很可能失败。若确认是 Ren'Py 游戏，"
            "请尝试以管理员身份运行本工具，或用 --all 重新确认。"
        )
    return chosen


class Session:
    """一次完整的注入会话：IPC + 注入 + 悬浮窗 + 清理。"""

    def __init__(self, args: argparse.Namespace, target: Candidate):
        self.args = args
        self.target = target
        self.log = get_logger("session")
        # 游戏端 connect 后立即上报 hooks，早于悬浮窗创建（同 say 竞态）：
        # 先记录确认状态，overlay 就绪后补发 mark_injected（绑定窗口显示）
        self._hooks_confirmed = False
        self.injector = Injector(target.pid, timeout=args.timeout)
        self.link = DialogueLink(
            token=secrets.token_hex(16),
            port=args.port,
            on_message=self._on_message,
            on_connect=self._on_connect,
            on_disconnect=self._on_disconnect,
        )
        self.overlay: StreamOverlayWindow | None = None
        self._stop = threading.Event()
        self._cleaned = False
        self._io_lock = threading.Lock()
        self._console: threading.Thread | None = None
        self._monitor: threading.Thread | None = None
        self._say_count = 0
        # 悬浮窗就绪前到达的 say 暂存（只保留最新一条，就绪后补推，不再静默丢弃）
        self._pending_say: dict | None = None

    # ------------------------------------------------------------ 启动

    def run(self) -> int:
        args = self.args
        port = self.link.start()
        self.log.info("对话接收通道就绪：127.0.0.1:%d", port)

        config = {
            "host": "127.0.0.1",
            "port": port,
            "token": self.link.token,
            "poll_hz": args.poll_hz,
            "notify": True,
        }
        try:
            outcome = self.injector.inject_agent(config)
        except InjectionError as exc:
            self.log.error("注入失败：%s", exc)
            self._cleanup(unload=False)
            return EXIT_FAILED

        if not outcome.ok:
            self.log.error("注入未成功，游戏内代理没有启动：%s", outcome.summary())
            self._cleanup(unload=True)
            return EXIT_FAILED

        info = (outcome.payload_result or {}).get("info") or {}
        self.log.info(
            "注入成功：Python %s（%s，%s），Hook 层=%s",
            outcome.python_version or info.get("py", "?"),
            outcome.python_dll,
            outcome.arch,
            ", ".join(info.get("layers", [])) or "待主线程注册",
        )

        self._start_monitor()
        self._start_console()

        if args.no_overlay:
            return self._run_console_mode()
        return self._run_overlay_mode()

    def _flush_pending_say(self) -> None:
        """悬浮窗就绪后补推暂存的最新一条 say（注入时正显示的台词最常见）。

        此前该窗口内的 say 会被静默丢弃，且游戏端去重已记发布、无法重发，
        导致该句永远不被翻译；暂存补推修复这一缺陷。
        """
        pending = self._pending_say
        if pending is None or self.overlay is None:
            return
        self._pending_say = None
        self.overlay.push_say(
            pending["who"], pending["what"], source=pending["src"], ts=pending["ts"]
        )
        self.log.info("已补推悬浮窗就绪前捕获的台词：%.40r", pending["what"])

    def _run_overlay_mode(self) -> int:
        app_config = config.load_config()  # 本地 config.json（窗口尺寸 / 自动翻译 / API）
        game_dir = os.path.dirname(self.target.exe) if self.target.exe else ""
        self.overlay = StreamOverlayWindow(
            target_pid=self.target.pid,
            dock=self.args.dock,
            # 正文窗尺寸来自 config.json 的 stream_window_*
            width=app_config.stream_window_width,
            height=app_config.stream_window_height,
            app_config=app_config,
            game_dir=game_dir,
            # 重启实参（设置窗口自动重启用）：cli 层持有目标 PID，宿主只透传
            restart_args=["--pid", str(self.target.pid)],
            on_quit=self._request_stop,
        )
        self._flush_pending_say()  # 补推就绪前捕获的台词（此窗口内丢失的根治）
        self._flush_injected()  # 补发注入确认：显示绑定窗口（hooks 早到竞态的根治）
        self.overlay.set_status(self._status_text("等待游戏端上报…"))
        self.overlay.hint(
            f"已注入 pid={self.target.pid}（{self.target.name}）。"
            "拖动标题或正文任一窗口可整体移动；双击锁定/解锁位置；"
            "锁定后单击把原文流式翻译成中文；滚轮可回看当前对话全文；"
            "控制台可输入 h/hide、d/dock、u/unload、q/quit。"
        )
        self._install_signal_handler()
        try:
            self.overlay.run()
        finally:
            self._cleanup(unload=True)
        return EXIT_OK

    def _run_console_mode(self) -> int:
        self.log.info("未启用悬浮窗，对话将直接打印到控制台。按 Ctrl+C 结束。")
        self._install_signal_handler()
        try:
            while not self._stop.wait(0.4):
                self._check_game_alive()
        except KeyboardInterrupt:  # pragma: no cover - Ctrl+C
            self.log.info("收到中断信号。")
        finally:
            self._cleanup(unload=True)
        return EXIT_OK

    # ------------------------------------------------------------ 消息处理

    def _on_message(self, message: dict, peer: PeerState) -> None:
        kind = message.get("t")
        if kind == "say":
            self._say_count += 1
            who = str(message.get("who") or "")
            what = str(message.get("what") or "")
            if self.args.no_overlay:
                print(f"[{who or '-'}] {what}")
            if self.overlay is not None:
                self.overlay.push_say(who, what, source=str(message.get("src") or ""))
            else:
                # 悬浮窗尚在构造（注入时正显示的台词最常见）：暂存最新一条，
                # 就绪后由 _flush_pending_say 补推，不再静默丢弃
                self._pending_say = {
                    "who": who,
                    "what": what,
                    "src": str(message.get("src") or ""),
                    "ts": message.get("ts"),
                }
        elif kind == "choice":
            items = [str(item) for item in message.get("items") or []]
            effects = message.get("effects")
            if self.args.no_overlay:
                printable = "  ".join(f"{idx}.{item}" for idx, item in enumerate(items, 1))
                print(f"[选项] {printable}" if printable else "[选项]（空）")
            if self.overlay is not None:
                self.overlay.push_choice(
                    items,
                    who=str(message.get("who") or ""),
                    what=str(message.get("what") or ""),
                    effects=effects if isinstance(effects, list) else None,
                )
        elif kind == "choice_pick":
            index = message.get("index", -1)
            caption = str(message.get("caption") or "")
            if self.args.no_overlay:
                print(f"[选择] {caption or '<未知>'}")
            if self.overlay is not None:
                self.overlay.push_choice_pick(index, caption)
        elif kind == "log":
            log_from_game(str(message.get("level", "info")), str(message.get("msg", "")))
        elif kind == "hooks":
            layers = message.get("layers") or []
            self.log.info(
                "游戏端确认 Hook 层：%s", ", ".join(str(item) for item in layers) or "<空>"
            )
            self._hooks_confirmed = True
            if self.overlay is not None:
                self.overlay.set_status(self._status_text(f"Hook {len(layers)} 层"))
                self.overlay.hint("Hook 就绪：" + ("、".join(str(item) for item in layers) or "无"))
                # 注入成功确认：入口条并入标题窗（注入强相关功能入口，如预构建翻译缓存）
                self.overlay.mark_injected()
        elif kind == "bye":
            stats = message.get("stats") or {}
            self.log.info("游戏端代理已卸载：%s", stats)
        else:
            self.log.debug("未知消息类型：%s", kind)

    def _on_connect(self, peer: PeerState) -> None:
        self.log.info("已连接游戏端 pid=%s python=%s", peer.pid, peer.py_version)
        if self.overlay is not None:
            self.overlay.set_status(self._status_text("已连接"))

    def _on_disconnect(self, peer: PeerState) -> None:
        if self.overlay is not None:
            self.overlay.set_status(self._status_text("连接断开"))
        if not self._stop.is_set():
            self.log.warning("与游戏端的连接断开，代理可能已被卸载或游戏正在退出。")

    def _flush_injected(self) -> None:
        """注入确认补发：hooks 早于悬浮窗就绪时，就绪后补调 mark_injected。

        与 :meth:`_flush_pending_say` 同构的竞态处理 —— 游戏端 connect 后
        立即上报 hooks，而悬浮窗在 config 加载后才创建；未确认时不发，
        已确认则幂等补发（入口条并入标题窗，预构建入口可用）。
        """
        if self._hooks_confirmed and self.overlay is not None:
            self._hooks_confirmed = False  # 补发即消费（幂等：重复调用无副作用）
            self.overlay.mark_injected()

    def _status_text(self, extra: str) -> str:
        return (
            f"renpy-overlay · pid={self.target.pid} · {self.target.name} · "
            f"已捕获 {self._say_count} 条 · {extra}"
        )

    # ------------------------------------------------------------ 后台线程

    def _start_monitor(self) -> None:
        self._monitor = threading.Thread(target=self._monitor_loop, name="game-monitor")
        self._monitor.daemon = True
        self._monitor.start()

    def _monitor_loop(self) -> None:
        gone_since: float | None = None
        while not self._stop.wait(2.0):
            stats = self.link.seconds_since_last_message()
            if psutil.pid_exists(self.target.pid):
                gone_since = None
                if stats > 20 and self.link.connected:
                    self.log.warning("%.0f 秒未收到游戏端消息（游戏可能被暂停或卡住）", stats)
                continue
            if gone_since is None:
                gone_since = time.time()
                if self.args.idle_exit <= 0:
                    # idle_exit=0：发现即退，不再多等一个轮询周期才二次判定
                    self.log.warning("游戏进程 %d 已退出，立即自动关闭。", self.target.pid)
                    self._request_stop()
                    return
                self.log.warning(
                    "游戏进程 %d 已退出，%.0f 秒后自动关闭。", self.target.pid, self.args.idle_exit
                )
                continue
            if time.time() - gone_since >= self.args.idle_exit:
                self.log.info("目标进程已退出，正在清理并关闭。")
                self._request_stop()
                return

    def _check_game_alive(self) -> None:
        if not psutil.pid_exists(self.target.pid):
            self.log.warning("游戏进程 %d 已退出。", self.target.pid)
            self._request_stop()

    def _start_console(self) -> None:
        if not picker.is_interactive():
            self.log.debug("标准输入不是终端，跳过控制台命令读取。")
            return
        self._console = threading.Thread(target=self._console_loop, name="console-keys")
        self._console.daemon = True
        self._console.start()

    def _console_loop(self) -> None:  # pragma: no cover - 交互式输入
        self.log.info("控制台命令：h=隐藏/显示，d=恢复自动停靠，u=卸载代理，s=状态，q=退出")
        while not self._stop.is_set():
            try:
                line = sys.stdin.readline()
            except (OSError, ValueError):
                return
            if not line:
                return
            command = line.strip().lower()
            if not command:
                continue
            if command in ("h", "hide", "show", "toggle"):
                if self.overlay is not None:
                    self.overlay.toggle_visible()
                else:
                    self.log.info("当前模式没有悬浮窗。")
            elif command in ("d", "dock"):
                if self.overlay is not None:
                    self.overlay.reset_position()
                else:
                    self.log.info("当前模式没有悬浮窗。")
            elif command in ("u", "unload"):
                self.log.info("执行卸载：%s", self._unload_agent().summary())
            elif command in ("s", "status"):
                self.log.info("代理状态：%s", self._query_status().summary())
            elif command in ("q", "quit", "exit"):
                self._request_stop()
                return
            else:
                self.log.info("未知命令：%s", command)

    # ------------------------------------------------------------ 退出与清理

    def _install_signal_handler(self) -> None:
        def handler(_signum, _frame):
            self.log.info("收到 Ctrl+C，正在退出。")
            self._request_stop()

        try:
            signal.signal(signal.SIGINT, handler)
        except (ValueError, OSError):  # pragma: no cover - 非主线程
            pass

    def _request_stop(self) -> None:
        first = not self._stop.is_set()
        self._stop.set()
        if first and self.overlay is not None:
            # 仅在首次请求时通知界面，避免"界面发起退出 → 回调再请求退出"的自我循环
            self.overlay.request_close()

    def _unload_agent(self):
        with self._io_lock:
            try:
                return self.injector.unload_agent()
            except InjectionError as exc:
                self.log.warning("卸载代理失败：%s", exc)
            except OSError as exc:
                self.log.warning("卸载代理时与目标进程通信失败：%s", exc)
        return None

    def unload_agent(self):
        """卸载游戏内代理（供命令行 --unload 与控制台命令调用）。"""
        return self._unload_agent()

    def _query_status(self):
        with self._io_lock:
            try:
                return self.injector.query_status()
            except InjectionError as exc:
                self.log.warning("查询状态失败：%s", exc)
        return None

    def query_status(self):
        """查询游戏内代理状态（供命令行 --status 与控制台命令调用）。"""
        return self._query_status()

    def _cleanup(self, unload: bool = True) -> None:
        if self._cleaned:
            return
        self._cleaned = True
        self._stop.set()
        self.log.info("开始清理（共捕获 %d 条对话）…", self._say_count)

        # 1) 先让游戏端卸载，避免清理过程中还在产生新消息
        if unload and psutil.pid_exists(self.target.pid):
            outcome = self._unload_agent()
            if outcome is not None:
                self.log.info("游戏端清理结果：%s", outcome.summary())

        # 2) 停止接收端
        self.link.stop()

        # 3) 销毁界面
        if self.overlay is not None:
            try:
                self.overlay.close()
            except Exception:  # pragma: no cover
                self.log.debug("关闭悬浮窗时出现异常", exc_info=True)
            self.overlay = None

        # 4) 释放远程内存 + 关闭句柄
        try:
            self.injector.close()
        except Exception:  # pragma: no cover
            self.log.exception("关闭注入器时出现异常")

        self.log.info(
            "清理完成：远程内存已释放、进程句柄已关闭、%s",
            "游戏端代理已卸载" if unload else "游戏端代理保持运行",
        )


def _run_skip_injection_mode(args: argparse.Namespace, selected_dir: str) -> int:
    """跳过注入模式（需求 .raw_plans/future_跳过注入.txt）：不注入，直接以手动
    选择的数据目录运行悬浮窗，向非 Ren'Py 游戏提供部分功能。

    - 数据目录经 :func:`picker.resolve_cache_dir` 三规则解析，解析结果的父目录
      作为 game_dir 交既有存储管线（截图翻译/听歌识曲/AI 对话/翻译缓存四库，
      已存在的数据库不会被覆盖，缺失则新建）；
    - 单击翻译/自动翻译依赖注入捕获游戏文本，本模式不可用（入口已禁用）；
    - 无游戏进程可监控：不启动 IPC 接收端与进程监控线程，悬浮窗关闭即退出；
    - 提示用户以窗口化运行游戏，悬浮窗保持置顶（快捷菜单全部功能可用）。
    """
    log = get_logger("cli")
    cache_dir = picker.resolve_cache_dir(Path(selected_dir))
    game_dir = str(cache_dir.parent)
    log.info("跳过注入模式：数据目录 %s（game_dir=%s）", cache_dir, game_dir)

    app_config = config.load_config()  # 本地 config.json（窗口尺寸 / API / 截图等）
    stop = threading.Event()
    holder: dict[str, StreamOverlayWindow | None] = {"overlay": None}

    def request_stop() -> None:
        first = not stop.is_set()
        stop.set()
        if first and holder["overlay"] is not None:
            holder["overlay"].request_close()

    overlay = StreamOverlayWindow(
        target_pid=0,
        dock=args.dock,
        width=app_config.stream_window_width,
        height=app_config.stream_window_height,
        app_config=app_config,
        game_dir=game_dir,
        skip_injection=True,
        # 重启透传用户原始选择的数据目录（不可用 game_dir 回推：
        # resolve_cache_dir 对「直接选 renpy_overlay_cache 目录」不幂等）
        restart_args=["--data-dir", selected_dir],
        on_quit=request_stop,
    )
    holder["overlay"] = overlay
    overlay.set_status("跳过注入模式 · 置顶显示")
    overlay.hint(
        "跳过注入模式：请以窗口化运行游戏并保持其在悬浮窗下方。"
        "快捷菜单全部功能可用（截图翻译/听歌识曲/AI 对话/历史）；"
        "单击与自动翻译需注入捕获游戏文本，本模式不可用。"
    )

    def handler(_signum, _frame) -> None:
        log.info("收到 Ctrl+C，正在退出。")
        request_stop()

    try:
        signal.signal(signal.SIGINT, handler)
    except (ValueError, OSError):  # pragma: no cover - 非主线程
        pass
    atexit.register(overlay.close)  # 兜底：异常退出路径也关闭界面

    try:
        overlay.run()
    finally:
        stop.set()
        try:
            overlay.close()
        except Exception:  # pragma: no cover
            log.debug("关闭悬浮窗时出现异常", exc_info=True)
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    logs.force_utf8_stdio()  # 先于参数解析：保证 --help 里的中文在 GBK 控制台也能正常输出
    args = build_parser().parse_args(argv)
    # 双 exe 启动形态：renpy-overlay-nolog.exe（frozen exe 名判定，见
    # launch_mode）为静默模式——日志文件通道完全禁用；源码态恒为普通模式
    nolog = launch_mode.is_nolog_mode()
    log_path = logs.setup_logging(
        level=args.log_level,
        log_dir=args.log_dir,
        log_file=args.log_file,
        write_file=not nolog,
    )
    log = get_logger("cli")
    win32api.enable_dpi_awareness()
    log.info(
        "renpy-overlay 启动：本进程 pid=%d，模式=%s，日志文件=%s",
        os.getpid(),
        "nolog（静默）" if nolog else "console",
        log_path if log_path else ("<已禁用>" if nolog else "<仅控制台>"),
    )

    if not win32api.IS_WINDOWS:
        log.error("本项目仅支持 Windows。")
        return EXIT_FAILED

    if args.list:
        candidates = discovery.enumerate_candidates(include_all=args.all)
        discovery.print_candidates(candidates)
        return EXIT_OK

    # --data-dir 直通跳过注入模式（重启透传入口，跳过目标选择界面）
    if args.data_dir and not (args.pid or args.unload or args.status):
        return _run_skip_injection_mode(args, args.data_dir)

    target = _select_target(args)
    if target is None:
        return EXIT_OK
    if isinstance(target, picker.SkipSelection):
        return _run_skip_injection_mode(args, target.path)

    session = Session(args, target)
    atexit.register(session._cleanup, False)  # 兜底：异常退出路径也不留下句柄与远程内存

    if args.unload:
        outcome = session.unload_agent()
        if outcome is None:
            log.error("卸载失败（无法与目标进程建立注入通道）。")
            return EXIT_FAILED
        log.info("卸载动作完成：%s", outcome.summary())
        return EXIT_OK if outcome.ok else EXIT_FAILED

    if args.status:
        outcome = session.query_status()
        if outcome is None:
            log.error("状态查询失败。")
            return EXIT_FAILED
        log.info("状态：%s", outcome.summary())
        return EXIT_OK if outcome.ok else EXIT_FAILED

    try:
        return session.run()
    except KeyboardInterrupt:  # pragma: no cover
        log.info("收到中断信号，退出中。")
        session._cleanup(unload=True)
        return EXIT_INTERRUPTED
    except InjectionError as exc:
        log.error("注入失败：%s", exc)
        session._cleanup(unload=False)
        return EXIT_FAILED
