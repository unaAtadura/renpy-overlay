"""遥控器自动化:周期截图 + 画面签名变化检测(双算法)+ 自动翻译的控制器与缓存。

需求（future_截图翻译功能补充_遥控截图自动化）：基于遥控截图实现的自动化
截屏翻译——

- 快捷菜单「遥控器自动化: 关/开」开关：开启前提为 A/B 已生成（快捷键
  模式开启中），否则经宿主提示并保持关闭；退出快捷键模式自动复位为关
  （用户决议 A3：菜单项始终可点 + 点击提示）；
- A（触发器）左键单击启动第一轮截图翻译并进入自动状态；自动状态中再次
  单击 A = 重启一轮（重置基准并立即提交，周期继续，用户决议 A5）；
- B（瞄准器）离开装填区域或切换装填目标 → 停止周期、重置变化状态，等待
  再次点击 A 开始第一轮；
- 周期截图按 ``remote_screenshot_interval``(默认 0.5s)调度,画面签名比较
  近两次画面,变化才进入翻译流程——签名算法由 ``remote_signature_algo``
  在启动时选定并注入(构造期固定,运行中修改需重启生效):
  1 = 精确哈希(原始像素 SHA-256,仅像素完全一致判同,默认);
  2 = 感知签名(32x16 灰度均值网格 + 阈值相似,容忍屏幕噪点与像素偏移);
  两套算法的行为差异与实机对照结论见 :class:`SignatureScheme` 与各算法节;
- 自动化域达到并发上限（`screenshot_api_concurrency`）或抓屏时序锁被占
  期间保持截图变化状态、继续周期截图但不再比较；线路通畅后把新的截图
  先查缓存、未命中才提交（用户决议 A7），域内最多 `max_inflight` 个在途；
- 【多瞄准器】（remote_screenshot_aimer_count > 1）：A 单击携带按区域
  创建序排序的装填目标列表进入批量轮——统一轮询（每 tick 一次抓取全部
  区域）+ 独立判变（各瞄准器自有基准/稳定观察/变化状态）+ 并发提交
  （上限 `max_inflight`，按创建序投递与回执续投）+ 整轮汇总一次上屏
  （所有区域回执到齐或看门狗超时后，按创建序带色块一次上屏；失败/空
  文本占位）；任一瞄准器装填变化/目标销毁 → 停止周期复位（roster 由
  下一次 A 单击重建）。单装填（len==1）走既有单值机制，行为逐行不变；
  单值机制与多瞄准器机制并存，互不干扰；
- 自动化每轮截图开始前隐藏瞄准器 B（仅 B；触发器 A 保持可见作缓存错误
  命中时用户单击 A 的手动兜底）——修订原 A4「全程不隐藏」决议：手动拖动
  B 引起的画面变化会污染判变与缓存命中判定;隐藏后不得自动恢复
  （防反复隐藏/显示的爆闪），须用户点击「显示遥控器」手动恢复；
  「隐藏遥控器」不停止自动化（决议 A6）；
- 译文进内存循环队列缓存(``remote_cache_size_count``,默认 50,仅存签名
  与译文,命中移尾),命中直接上屏(不发 API,自然不重复写库);
  成功翻译与手动截图翻译同规则落库 screenshot.db(库操作在宿主侧)。

【双算法并存 feat/exact-hash-experiment】实机对照实验(2026-11-14,Ripples
剧情 4 场)表明:目标游戏静止画面像素级稳定,精确哈希零漏检、感知签名
阈值边缘漏检 2 次(1.37% < 1.5%);精确哈希保留为默认算法(1),感知签名
从 dev 基线恢复为可切换算法(2)。分派方式:控制器与内存缓存只依赖
:class:`SignatureScheme` 策略接口(构造期注入);存储层按签名 BLOB 长度
自动分派(32B digest=精确 / 512B 网格=感知),两算法在
``screenshot_signature_cache`` 表混存互不误命中,无需迁移旧数据。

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

# ---- 画面签名算法标识(config.remote_signature_algo;新增方案在此注册) ---------

#: 1 = 精确哈希:原始像素 SHA-256,仅像素完全一致判同(默认)
SIGNATURE_ALGO_EXACT = 1
#: 2 = 感知签名:32x16 灰度均值网格 + 阈值相似(dev 基线行为)
SIGNATURE_ALGO_PERCEPTUAL = 2
#: 合法值集合(config 层与 :func:`signature_scheme_for_algo` 双重校验)
SIGNATURE_ALGOS = (SIGNATURE_ALGO_EXACT, SIGNATURE_ALGO_PERCEPTUAL)

Rect = tuple[int, int, int, int]  # (left, top, right, bottom),物理像素
#: 画面签名(按算法):精确哈希 = SHA-256 hex 字符串;感知签名 = 逐格灰度元组
Signature = str | tuple[int, ...]


# ---- 算法一:精确哈希(实机对照实验后保留为默认) ------------------------------


def exact_signature(image: Image.Image) -> Signature:
    """像素精确哈希:``mode|宽x高|`` 前缀 + 原始像素字节的 SHA-256(纯函数)。

    对 ``Image.tobytes()`` 无损原始字节做 SHA-256,前缀附带图像模式与尺寸
    防跨分辨率/跨模式字节流碰撞;仅像素完全一致才得到相同签名。1878x288
    RGB 约 1.6MB,单次 SHA-256 毫秒级,0.5s 周期无压力。
    """
    payload = f"{image.mode}|{image.width}x{image.height}|".encode("ascii") + image.tobytes()
    return hashlib.sha256(payload).hexdigest()


# ---- 算法二:感知签名(dev 基线恢复;网格灰度 + 阈值相似) ----------------------

#: 签名网格:灰度 32x16 = 512 格逐格均值(aHash 家族感知哈希)
SIGNATURE_SIZE = (32, 16)
#: 单格灰度差超过该值(0-255)才计入「变化格」:均值化后屏幕噪点与 OLED
#: 防烧屏像素偏移每格变化仅 1~2 级(实测 1px 平移最大 |Δ|=8,未超阈)
SIGNATURE_CELL_THRESHOLD = 8
#: 变化格占比达到该比例判为画面变化:真实漏检样本(1878x288 大横条区域仅
#: 角部字幕变化,dHash 距离仅 1)实测超阈占比 9.4%,同图/平移为 0%,
#: 取 1.5% 留约 5 倍裕量(实机对照:真实字幕变化可低至 1.37%,阈值边缘
#: 存在漏检窗口,精确哈希实验即因此保留为默认)
SIGNATURE_CHANGE_RATIO = 0.015


def grid_signature(image: Image.Image) -> Signature:
    """感知签名:灰度 32x16 均值网格(aHash 家族,纯函数,离线可测)。

    逐格灰度均值对「大画面小字幕」的内容变化敏感(64bit dHash 的梯度位在
    该场景信号趋零),而均值化又对屏幕噪点与像素偏移免疫;判变阈值见
    :data:`SIGNATURE_CELL_THRESHOLD` 与 :data:`SIGNATURE_CHANGE_RATIO`。
    """
    gray = image.convert("L").resize(SIGNATURE_SIZE, Image.LANCZOS)
    return tuple(gray.getdata())


def signature_change_ratio(a: Signature, b: Signature) -> float:
    """两签名的「变化格占比」=超阈格数 / 总格数(纯函数)。

    长度不一致(理论上仅常数变更后的跨版本残留)或空签名按 1.0 处理,
    保守判为变化。
    """
    if not a or len(a) != len(b):
        return 1.0
    over = sum(1 for x, y in zip(a, b, strict=False) if abs(x - y) > SIGNATURE_CELL_THRESHOLD)
    return over / len(a)


def signatures_similar(a: Signature, b: Signature) -> bool:
    """感知签名相似判定:变化格占比未达阈值即视为同一画面(纯函数)。"""
    return signature_change_ratio(a, b) < SIGNATURE_CHANGE_RATIO


# ---- 感知签名持久化参数(dev 基线恢复;与判变常量方向相反) --------------------

#: 持久化缓存命中判定:超阈格占比必须 ≤ 此值(0 = 零超阈格,仅零差异才复用)。
#: 与 :data:`SIGNATURE_CHANGE_RATIO`(判变灵敏度)方向相反:判变宁可误判变化
#: 不漏变化,缓存宁可漏命中不误命中——误命中的代价是把错误译文上屏,漏命中
#: 只多一次 vision API。
SIGNATURE_CACHE_HIT_RATIO = 0.0
#: 信息量护栏:签名极差(max-min)低于该值视为空白/纯色画面(黑场转场、
#: 过曝白屏、纯色载入页),拒绝写入持久化缓存——网格量化的「碰撞」唯一
#: 可能批量发生的来源。仅感知签名方案需要(精确哈希无量化碰撞)。
SIGNATURE_CACHE_INFORMATIVE_SPREAD = 16
#: 细比较候选上限:SQL 层区均值预筛后的幸存候选最多逐条细比 500 条(按
#: updated_ts 最新优先),防低对比画面查询把数千候选全部送进 Python 层;
#: 截断只会造成漏命中(走 API),是安全方向的退化。
SIGNATURE_CACHE_QUERY_LIMIT = 500
#: 区均值预筛阈值:8(格差阈值)+ 1(区均值 floor 取整裕量)。无损性:若全部
#: 512 格 |Δ|≤8 则每区 64 格均值差 ≤8(均值不等式);逆否成立——区均值差 >8
#: 必存在格差 >8 必不命中,故仅排除不可能命中的候选。
SIGNATURE_CACHE_PRESCREEN_TOLERANCE = 9


def region_means(signature: Signature) -> tuple[int, ...]:
    """签名的 8 区均值(4x2 分区,每区 8x8=64 格均值,纯函数,离线可测)。

    供感知签名持久化缓存的 SQL 层无损预筛:区均值差超过预筛阈值的候选
    不可能零超阈命中(见 :data:`SIGNATURE_CACHE_PRESCREEN_TOLERANCE` 注释),
    直接排除后仅幸存候选进入 Python 层细比较。
    """
    width, height = SIGNATURE_SIZE
    cell_w, cell_h = width // 4, height // 2  # 8x8=64 格/区
    means: list[int] = []
    for row in range(2):
        for col in range(4):
            total = 0
            for y in range(row * cell_h, (row + 1) * cell_h):
                base = y * width + col * cell_w
                total += sum(signature[base : base + cell_w])
            means.append(total // (cell_w * cell_h))
    return tuple(means)


def signatures_match_for_cache(a: Signature, b: Signature) -> bool:
    """感知方案持久化命中判定:零超阈格才视为同一画面(纯函数)。

    与 :func:`signatures_similar`(判变,阈值 0.015)分开定义,避免共用
    阈值常量造成「判变灵敏度」与「复用保守度」意外耦合。
    """
    return signature_change_ratio(a, b) <= SIGNATURE_CACHE_HIT_RATIO


def signature_is_informative(signature: Signature) -> bool:
    """签名是否含足够明暗结构(非空白/纯色画面,纯函数,感知方案写入准入)。"""
    return bool(signature) and (
        max(signature) - min(signature) >= SIGNATURE_CACHE_INFORMATIVE_SPREAD
    )


def bytes_to_signature(data: bytes) -> Signature:
    """签名反序列化:512 字节还原为逐格灰度元组(无损,纯函数;感知方案)。"""
    return tuple(data)


# ---- 持久化缓存参数(两算法共用;水位淘汰与签名长度无关) ----------------------

#: 水位淘汰:缓存条数超过容量上限时一次性采样删除至上限的 95%(下轮写入再
#: 触发自愈),避免逐条触发的高频全表扫描;单次淘汰量约容量的 5%。
CACHE_PRUNE_WATERMARK_RATIO = 0.95
#: 冷端候选比例:随机采样仅在按 updated_ts 最旧的该比例条目内进行——最新
#: 条目结构性免疫误删,被命中刷新过的条目移出候选区(顺序重玩轨迹 100%
#: 保护),冷区段仍被均匀稀释(消除 FIFO/LRU 的「整章归零」方向性缺陷)。
CACHE_PRUNE_CANDIDATE_FRACTION = 0.5


# ---- 签名序列化(按类型分派;宿主持久化接线共用) ------------------------------


def signature_to_bytes(signature: Signature) -> bytes:
    """签名序列化(按类型分派):精确哈希 hex → 32 字节;感知网格 → 512 字节。

    存储层 ``signature`` BLOB 列同时承载两种长度,查询/写入去重按长度自动
    分派(32B digest 仅匹配 digest 行,512B 网格仅进入感知预筛+细比较),
    两算法混存互不误命中,无需算法标识列或分表(详见 store.py 模块注释)。
    """
    if isinstance(signature, str):
        return bytes.fromhex(signature)
    return bytes(signature)


def signature_means(signature: Signature) -> tuple[int, ...] | None:
    """持久化预筛列数据:感知签名 → 8 区均值;精确哈希 → None(无区均值语义)。"""
    if isinstance(signature, str):
        return None
    return region_means(signature)


# ---- 算法策略对象(构造期注入控制器;调用方零感知具体算法) --------------------


class SignatureScheme:
    """画面签名算法策略:判变 / 稳定确认 / 缓存命中 / 序列化的统一分派入口。

    控制器与内存缓存只依赖本接口,不感知具体算法;新增方案时增加常量、
    实现子类并在 :data:`SIGNATURE_SCHEMES` 注册即可,调用方(控制器 /
    宿主接线 / 存储层)签名不变。算法在启动时按 ``remote_signature_algo``
    经 :func:`signature_scheme_for_algo` 选定并构造期注入(运行中修改配置
    需重启生效——中途换算法会使内存缓存与基准签名的语义错乱)。
    """

    algo_id: int = 0
    algo_name: str = "未定义"

    def signature_for(self, image: Image.Image) -> Signature:
        """图像 → 签名(每轮截图后调用)。"""
        raise NotImplementedError

    def is_change(self, current: Signature, baseline: Signature) -> bool:
        """判变:True = 画面已变化(进入稳定观察/翻译流程)。"""
        raise NotImplementedError

    def is_stable(self, current: Signature, candidate: Signature) -> bool:
        """稳定确认(settle):True = 与候选为同一画面,观察计数可推进。"""
        raise NotImplementedError

    def cache_hit(self, known: Signature, query: Signature) -> bool:
        """内存缓存命中判定(与持久层同向:宁漏命中不误命中)。"""
        raise NotImplementedError

    def to_bytes(self, signature: Signature) -> bytes:
        """持久化序列化(存储层按返回长度自动分派算法)。"""
        raise NotImplementedError

    def informative(self, signature: Signature) -> bool:
        """持久化写入准入护栏(精确哈希恒 True:无量化碰撞)。"""
        raise NotImplementedError

    def short_tag(self, signature: Signature) -> str:
        """日志摘要([hash-exp] 行的 hash= 字段)。"""
        raise NotImplementedError


class _ExactHashScheme(SignatureScheme):
    """算法 1:像素精确哈希(判变/稳定/命中全部退化为严格相等)。"""

    algo_id = SIGNATURE_ALGO_EXACT
    algo_name = "精确哈希(SHA-256 像素摘要)"

    def signature_for(self, image: Image.Image) -> Signature:
        return exact_signature(image)

    def is_change(self, current: Signature, baseline: Signature) -> bool:
        return current != baseline

    def is_stable(self, current: Signature, candidate: Signature) -> bool:
        return current == candidate

    def cache_hit(self, known: Signature, query: Signature) -> bool:
        return known == query

    def to_bytes(self, signature: Signature) -> bytes:
        return bytes.fromhex(signature)  # type: ignore[arg-type]

    def informative(self, signature: Signature) -> bool:
        return True  # 无量化碰撞:任何像素不同的画面必不同 digest,写入恒安全

    def short_tag(self, signature: Signature) -> str:
        return signature[:16]  # type: ignore[return-value]


class _PerceptualGridScheme(SignatureScheme):
    """算法 2:感知签名(dev 基线;相似判定贯穿判变/稳定/内存命中)。"""

    algo_id = SIGNATURE_ALGO_PERCEPTUAL
    algo_name = "感知签名(32x16 灰度均值网格)"

    def signature_for(self, image: Image.Image) -> Signature:
        return grid_signature(image)

    def is_change(self, current: Signature, baseline: Signature) -> bool:
        return not signatures_similar(current, baseline)

    def is_stable(self, current: Signature, candidate: Signature) -> bool:
        return signatures_similar(current, candidate)

    def cache_hit(self, known: Signature, query: Signature) -> bool:
        return signatures_similar(known, query)

    def to_bytes(self, signature: Signature) -> bytes:
        return bytes(signature)  # type: ignore[arg-type]

    def informative(self, signature: Signature) -> bool:
        return signature_is_informative(signature)  # type: ignore[arg-type]

    def short_tag(self, signature: Signature) -> str:
        return f"grid{signature[0]:03d}..{signature[-1]:03d}(n={len(signature)})"  # type: ignore[operator,index]


#: 两算法单例(无状态,进程级复用)
EXACT_HASH_SCHEME = _ExactHashScheme()
PERCEPTUAL_GRID_SCHEME = _PerceptualGridScheme()
#: 算法标识 → 策略实例注册表(新增方案:加常量 + 子类 + 此处一行)
SIGNATURE_SCHEMES = {
    SIGNATURE_ALGO_EXACT: EXACT_HASH_SCHEME,
    SIGNATURE_ALGO_PERCEPTUAL: PERCEPTUAL_GRID_SCHEME,
}


def signature_scheme_for_algo(algo: object) -> SignatureScheme:
    """算法标识 → 策略实例;非法/未实现值降级回精确哈希并记 WARNING。

    与 config 层校验(``_read_signature_algo``)双保险:任何漏网的非法值
    在构造控制器时也会被拦下,绝不静默走错算法。"""
    if isinstance(algo, bool) or not isinstance(algo, int) or algo not in SIGNATURE_SCHEMES:
        logger.warning(
            "remote_signature_algo 非法/未实现(%r,仅支持 %s),回退 %d(%s)",
            algo,
            "/".join(str(a) for a in SIGNATURE_ALGOS),
            SIGNATURE_ALGO_EXACT,
            EXACT_HASH_SCHEME.algo_name,
        )
        return EXACT_HASH_SCHEME
    return SIGNATURE_SCHEMES[algo]


class RemoteAutoCache:
    """自动化翻译的内存循环队列缓存:仅存(签名, 译文),命中移尾。

    需求:新内容顶掉最早内容;翻译成功时添加到队列末尾;缓存命中时把
    命中条目移动到队列末尾。容量下限 1(配置层已做非法值回退,此处防御
    再钳制)。仅进程内存,不持久化、不含图像数据(精确哈希 64 字符 hex /
    感知网格 512 元组);命中判定经 :class:`SignatureScheme` 按算法分派
    (精确=完全一致/感知=相似),进程启动即空,无跨算法残留问题。
    """

    def __init__(self, capacity: int, scheme: SignatureScheme = EXACT_HASH_SCHEME) -> None:
        self._capacity = max(1, int(capacity))
        self._scheme = scheme  # 与控制器同 scheme,构造期固定
        self._entries: list[tuple[Signature, str]] = []  # 队首最早 → 队尾最新

    @property
    def capacity(self) -> int:
        return self._capacity

    def __len__(self) -> int:
        return len(self._entries)

    def put(self, signature: Signature, text: str) -> None:
        """翻译成功写入队尾;超出容量则淘汰队首(新顶旧)。"""
        self._entries.append((signature, str(text)))  # 签名原样存储(str hex / tuple 网格均不可变)
        while len(self._entries) > self._capacity:
            self._entries.pop(0)
            logger.debug("遥控器自动化缓存已满，淘汰最早条目（容量 %d）", self._capacity)

    def lookup(self, signature: Signature) -> str | None:
        """按算法命中判定(精确=完全一致/感知=相似):返回译文并移尾;未命中返回 None。"""
        for index, (known, text) in enumerate(self._entries):
            if self._scheme.cache_hit(known, signature):
                self._entries.append(self._entries.pop(index))
                logger.debug("遥控器自动化缓存命中（命中条目已移至队尾）")
                return text
        return None

    def clear(self) -> None:
        """清空全部条目（截图提示词 profile 变更时由宿主调用）。"""
        self._entries.clear()


# ---- 默认实现（惰性导入，便于离线测试注入替身） ----------------------------------


def _default_timer_factory(interval_ms: int, on_tick: Callable[[], None]) -> object:
    """真实计时器工厂：QTimer 周期触发（主线程事件循环驱动）。"""
    from PyQt6.QtCore import QTimer  # noqa: PLC0415 - 惰性导入

    timer = QTimer()
    timer.setInterval(int(interval_ms))
    timer.timeout.connect(on_tick)
    return timer


class _AimerState:
    """多瞄准器批量轮的单瞄准器状态（roster 成员，按区域创建序排列）。

    字段与单瞄准器机制的同名标量一一对应（``_baseline``/``_pending_change``
    /``_in_flight``/``_pending_region``/settle 三态），语义相同、作用域
    限本瞄准器；``ready`` 为多瞄准器专有（变化已确认、待投递 pass 缓存
    /提交），``use_cache`` 支撑重启轮跳缓存强制提交（决议 A5 批量化）。
    """

    __slots__ = (
        "target",
        "color",
        "image",
        "baseline",
        "pending_change",
        "in_flight",
        "pending_region",
        "settle_pending",
        "settle_candidate",
        "settle_count",
        "settle_refresh_streak",
        "ready",
        "use_cache",
    )

    def __init__(self, target) -> None:
        self.target = target
        self.color = getattr(target, "border_color", None)  # 边框色（wave 色块用）
        self.image: Image.Image | None = None  # 就绪待提交的最新抓屏（提交时消费）
        self.baseline: Signature | None = None  # 基准签名(首轮/命中/提交时更新)
        self.pending_change = False  # 截图变化状态（忙碌期间保持，恢复后确认）
        self.in_flight = False  # 本瞄准器提交的翻译在途中（宿主回执清除）
        self.pending_region: tuple[int, int] | None = None  # 在途请求的抓屏区域尺寸
        self.settle_pending = False  # 稳定观察中（判变通过后等待连续相似帧）
        self.settle_candidate: Signature | None = None  # 观察候选帧哈希
        self.settle_count = 0  # 已确认与候选相似的帧数（含进入帧）
        self.settle_refresh_streak = 0  # settle 候选连续刷新计数（噪声观测）
        self.ready = False  # 变化已确认待提交（投递 pass 缓存命中/提交时消费）
        self.use_cache = True  # False = 重启轮跳过两级缓存强制提交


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
    - ``is_busy``：宿主自动化域忙碌查询（容量满/抓屏时序锁被占；不再合并
      翻译/识曲/对话等无关域）；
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
    - ``capture_fn`` / ``bbox_provider`` / ``timer_factory``:截图函数、
      区域换算与计时器工厂(离线测试注入 stub,缺省为真实实现);
    - ``scheme``:画面签名算法策略(:class:`SignatureScheme`,缺省精确哈希;
      host_core 按 ``remote_signature_algo`` 注入;判变/稳定/缓存命中/序列化
      统一经其分派,构造期固定,运行中修改配置需重启生效);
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
        persistent_put: Callable[[Signature, str, int | None, int | None, int | None], None]
        | None = None,
        settle_frames: int = 1,
        settle_callback: Callable[[bool], None] | None = None,
        scheme: SignatureScheme | None = None,
        display_batch: Callable[[list, bool], None] | None = None,
        max_inflight: int = 1,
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
        # 周期下限 100ms 双保险(配置层已按 0.1s 下限回退,此处防御硬钳制)
        self._interval_ms = max(100, int(float(interval) * 1000))
        # 画面签名算法策略(构造期固定;None = 默认精确哈希。host_core 按
        # config.remote_signature_algo 经 signature_scheme_for_algo 注入,
        # 运行中修改配置需重启生效——中途换算法会使内存缓存与基准签名语义错乱)
        self._scheme = scheme if scheme is not None else EXACT_HASH_SCHEME
        self._cache = RemoteAutoCache(cache_size, self._scheme)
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
        # 多瞄准器 wave 汇总上屏回调（可选注入；None = 多瞄准器轮不上屏，
        # 仅缓存/落库）：参数 (segments, first)，first=True 清屏重开汇总窗口
        if display_batch is not None and not callable(display_batch):
            raise TypeError(
                "RemoteAutomationController 注入参数 display_batch 必须可调用"
                f"或 None（收到 {type(display_batch).__name__}）"
            )
        self._display_batch = display_batch
        # 多瞄准器并发提交上限（feat/api-concurrency）：1 = 既有严格串行；
        # 由宿主按 screenshot_api_concurrency 注入，与域槽容量同源。
        self._max_inflight = max(1, int(max_inflight))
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
        self._pending_region: tuple[int, int] | None = (
            None  # 在途请求的抓屏区域尺寸（回执写入缓存用）
        )
        self._settle_pending = False  # 稳定观察中（判变通过后等待连续相似帧）
        self._settle_candidate: Signature | None = None  # 观察候选帧哈希(最后一张变化帧)
        self._settle_count = 0  # 已确认与候选相似的帧数（含进入帧）
        self._timer: object | None = None
        # 轮次世代号（feat/api-concurrency）：重启轮/停止周期/装填变化时自增；
        # 宿主提交时捕获、回执时不符则丢弃，避免并发后旧轮迟到结果污染新轮。
        self._generation = 0
        # ---- 实验观测（[hash-exp] 日志专用，不影响行为） ----
        self._exp_seq = 0  # 周期 tick 轮次计数（首轮/重启轮不计入）
        self._settle_refresh_streak = 0  # settle 候选连续刷新计数（像素噪声观测）
        # ---- 多瞄准器批量轮（len==1 单装填恒 None，走既有单值机制） ----
        self._aimers: list[_AimerState] | None = None  # roster（区域创建序）
        self._wave_open = False  # 汇总窗口：整轮一次上屏后关闭
        self._round_results: dict[int, tuple[object, str, bool]] = {}  # 本轮到齐结果
        self._multi_settle_active = False  # 任一瞄准器观察中的聚合提示态

    def clear_cache(self) -> None:
        """清空内存译文缓存（截图提示词 profile 变更，避免旧语言译文继续命中）。"""
        self._cache.clear()
        logger.info("遥控器自动化内存缓存已清空（截图提示词 profile 变更）")

    # ---- 状态检视（QuickMenu 文案用） -------------------------------------------

    @property
    def enabled(self) -> bool:
        """菜单开关当前态（「遥控器自动化: 关/开」文案依据）。"""
        return self._enabled

    @property
    def remote_hidden(self) -> bool:
        """A/B 当前是否被用户隐藏（「隐藏遥控器/显示遥控器」文案依据）。"""
        return bool(self._get_windows_hidden())

    @property
    def generation(self) -> int:
        """当前轮次世代号（宿主回执校验用；每次启动/重启/停止轮次自增）。"""
        return self._generation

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
        化开启期间生效（需求「开启时」限定）。多瞄准器模式：任一 B 变化
        即停止周期并复位 roster（下一次 A 单击重建），抑制转发方逐区域处理。
        """
        if self._aimers is not None:
            # 多瞄准器：装填组合已变化，roster 失效 → 停止周期并复位
            if self._enabled or self._running:
                logger.info("遥控器自动化：瞄准器装填变化，停止自动截图")
            self._stop_cycle()
            return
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

        ``window`` 为装填目标列表（按截图区域创建序，多瞄准器契约）；
        兼容单窗口对象（既有测试/调用方）。ready 态 → 启动第一轮并进入
        auto；auto 态 → 重启一轮（重置基准并立即提交，周期继续，决议 A5）。
        len==1 走既有单值机制（行为逐行不变）；len>1 进入多瞄准器批量轮。
        """
        if not self._enabled or window is None:
            return
        targets = window if isinstance(window, list) else [window]
        if len(targets) > 1:
            self._start_round_multi(targets)
            return
        self._armed = targets[0]
        self._start_round()

    def _start_round(self) -> None:
        """首轮/重启轮共用入口：立即截图一轮并进入自动。

        首轮先查缓存（未命中提交；settle_frames>1 时进入稳定观察后提交）；
        重启轮（auto 态再次单击 A，决议 A5）作为缓存错误命中的人工兜底：
        跳过两级缓存与稳定观察，强制发起一次 API 翻译。
        """
        self._generation += 1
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
        logger.info("遥控器自动化：第一轮截图翻译已启动（周期 %d ms）", self._interval_ms)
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

    def _exp_tag(self, image: Image.Image, signature: Signature) -> str:
        """[hash-exp] 统一观测字段:签名摘要 + 图像尺寸/模式(供事后统计)。"""
        return (
            f"hash={self._scheme.short_tag(signature)} size={image.size[0]}x{image.size[1]}"
            f" mode={image.mode}"
        )

    def _on_tick(self) -> None:
        """周期 tick（主线程）：忙碌保持变化状态；恢复后先查缓存再提交。

        稳定观察(settle_frames>1):判变通过不立即提交,连续 N 帧与候选
        哈希一致才提交(过滤打字机逐字输出的中间态);观察期以候选为参照推进
        计数(与基准无关),画面持续变化则刷新候选。

        多瞄准器批量轮分流至 :meth:`_on_tick_multi`（统一轮询 + 独立判变
        + 并发投递 + 整轮汇总）；单瞄准器走既有标量状态机。
        """
        if self._aimers is not None:
            self._on_tick_multi()
            return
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
            logger.info("[hash-exp] tick seq=%d capture=failed(保持周期,下轮重试)", self._exp_seq)
            return  # 本轮抓屏失败：保持周期，下一 tick 重试
        image, current = capture
        tag = self._exp_tag(image, current)
        if self._in_flight:
            # 单瞄准器路径只跟踪一个在途：继续周期抓图/隐藏 B，但不比较/不提交
            # （并发容量仅用于多瞄准器批量轮）
            logger.debug("[hash-exp] tick seq=%d skip=in_flight(单瞄准器) %s", self._exp_seq, tag)
            return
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
            logger.info("[hash-exp] tick seq=%d recover_change=1 api=retry %s", self._exp_seq, tag)
            if self._begin_settle(current):
                return
            self._process_change(image, current)
            return
        if self._baseline is None:
            logger.info("[hash-exp] tick seq=%d baseline=none api=first %s", self._exp_seq, tag)
            if self._begin_settle(current):
                return
            self._process_change(image, current)
            return
        if self._scheme.is_change(current, self._baseline):
            logger.info(
                "[hash-exp] tick seq=%d change=y baseline=%s... %s",
                self._exp_seq,
                self._scheme.short_tag(self._baseline),
                tag,
            )
            if self._begin_settle(current):
                return
            self._process_change(image, current)
            return
        # 无变化(基准不随无变化的 tick 前移;精确哈希下仅像素完全一致判同,
        # 任何噪点/动画都算变化);
        # DEBUG 静默(与原感知签名同口径):静止画面每 tick 一条 INFO 会刷屏
        # (实验期曾升级 INFO 留痕,合并后回归长期运行口径;统计需求可临时
        # 调级别或 grep DEBUG 足迹)
        logger.debug("[hash-exp] tick seq=%d change=n api=none %s", self._exp_seq, tag)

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
            self._scheme.short_tag(current),
        )
        return True

    def _advance_settle(self, image: Image.Image, current: Signature) -> None:
        """稳定观察推进（观察态存在时的每个 tick）：以候选为参照。

        与候选哈希一致 → 计数推进,达 settle_frames 帧走变化路径(查缓存→
        提交);不一致(打字机继续输出或像素级噪声/动画)→ 刷新候选归 1,
        永不提交中间态。
        """
        if self._scheme.is_stable(current, self._settle_candidate):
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
        未命中且宿主有空闲槽位则提交 API（成功进入请求流程即重置变化状态，需求）；
        宿主恰好在途则保持变化状态等待恢复分支重试（自动化域最多 max_inflight
        个在途，单瞄准器路径恒为 1）。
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
                    logger.info("[hash-exp] decide mem_cache=miss db_cache=hit api=none %s", tag)
                else:
                    logger.info("[hash-exp] decide mem_cache=miss db_cache=miss api=next %s", tag)
            else:
                logger.info("[hash-exp] decide mem_cache=miss db_cache=off api=next %s", tag)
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
            logger.info("[hash-exp] api=submitted %s", self._exp_tag(image, current))
        else:
            self._pending_region = None
            self._pending_change = True
            logger.info("遥控器自动化：宿主忙碌拒绝提交，保持变化状态等待恢复")
            logger.info("[hash-exp] api=rejected(host busy) %s", self._exp_tag(image, current))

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
        return image, self._scheme.signature_for(image)

    # ---- 多瞄准器批量轮（len==1 单装填不走本节；机制说明见模块注释） ----

    @property
    def multi_active(self) -> bool:
        """是否处于多瞄准器批量轮（宿主据此分流回执/显示路径）。"""
        return self._aimers is not None

    def region_index_for(self, window) -> int | None:
        """目标窗口在当前 roster 中的序号（多瞄准器回执路由用；单装填 None）。"""
        if self._aimers is None:
            return None
        for index, aimer in enumerate(self._aimers):
            if aimer.target is window:
                return index
        return None

    def _aimer_bbox(self, target) -> Rect | None:
        """装填目标 → 区域 ltrb；目标失效（销毁竞态）返回 None（不抓屏）。"""
        try:
            return self._bbox_provider(target)
        except Exception:  # pragma: no cover - 窗口销毁竞态（真实路径）
            return None

    def _aimer_capture_by_bbox(self, bbox: Rect) -> Image.Image | None:
        """按 bbox 抓屏；普通抓屏失败返回 None（保持周期，下一 tick 重试）。"""
        try:
            return self._capture_fn(bbox)
        except Exception as exc:
            logger.warning("遥控器自动化周期截图失败：%s", exc)
            return None

    def _start_round_multi(self, targets: list) -> None:
        """多瞄准器首轮/重启轮：全量抓屏建立基准，进入批量自动状态。

        任一目标失效/抓屏失败即放弃本轮（不进入/不扰动既有自动状态，与
        单瞄准器首轮语义一致）；重启轮（auto 态再次单击 A）跳过两级缓存
        强制逐区域串行提交（决议 A5 批量化）。roster 由本次装填目标重建。
        """
        self._generation += 1
        if self._hide_arm is not None:
            self._hide_arm()
        captures: list[tuple[Image.Image, Signature]] = []
        for target in targets:
            bbox = self._aimer_bbox(target)
            if bbox is None:
                logger.info("遥控器自动化：装填目标区域不可用（窗口可能已销毁），放弃本轮")
                return
            image = self._aimer_capture_by_bbox(bbox)
            if image is None:
                logger.warning("遥控器自动化周期截图失败，放弃本轮")
                return
            captures.append((image, self._scheme.signature_for(image)))
        restart = self._running
        self._round_results.clear()
        self._aimers = [_AimerState(target) for target in targets]
        self._close_wave()
        for aimer, (image, sig) in zip(self._aimers, captures, strict=True):
            aimer.baseline = sig
            aimer.pending_change = False
            aimer.use_cache = not restart
            if restart:
                aimer.image = image
                aimer.ready = True  # 重启轮：跳缓存强制提交
            elif not self._begin_settle_state(aimer, sig):
                aimer.image = image
                aimer.ready = True
        if restart:
            logger.info(
                "遥控器自动化：重启一轮截图翻译（多瞄准器 %d 区域，周期继续，跳过缓存强制翻译）",
                len(targets),
            )
        else:
            self._running = True
            self._ensure_timer().start()
            logger.info(
                "遥控器自动化：第一轮截图翻译已启动（多瞄准器 %d 区域，周期 %d ms）",
                len(targets),
                self._interval_ms,
            )
        self._submit_ready_aimers()

    def _on_tick_multi(self) -> None:
        """多瞄准器周期 tick：统一轮询 + 独立判变/settle + 并发投递。"""
        if not self._enabled or not self._running:
            self._stop_cycle()
            return
        if not self._aimers:
            logger.info("遥控器自动化：装填目标已不存在，停止自动截图")
            self._stop_cycle()
            return
        if self._hide_arm is not None:
            self._hide_arm()
        busy = self._is_busy()
        for aimer in self._aimers:
            bbox = self._aimer_bbox(aimer.target)
            if bbox is None:
                logger.info("遥控器自动化：装填目标区域不可用（窗口可能已销毁），停止自动截图")
                self._stop_cycle()
                return
            image = self._aimer_capture_by_bbox(bbox)
            if image is None:
                continue  # 本瞄准器抓屏失败：保持周期，下一 tick 重试
            self._exp_seq += 1
            sig = self._scheme.signature_for(image)
            if busy:
                # 忙碌期间不比较：非在途瞄准器各自保持变化状态（A7 逐瞄准器化），
                # 稳定观察冻结（恢复后以恢复后画面为准）
                if not aimer.in_flight:
                    aimer.pending_change = True
                continue
            self._judge_aimer(aimer, image, sig)
        self._submit_ready_aimers()
        self._check_wave_close()

    def _judge_aimer(self, aimer: _AimerState, image: Image.Image, sig: Signature) -> None:
        """单瞄准器判变（稳定观察优先 → 恢复提交 → 基准缺失/判变）。"""
        if aimer.settle_pending:
            self._advance_settle_state(aimer, image, sig)
            return
        if aimer.ready or aimer.in_flight:
            # 变化已确认待提交/在途中：不再判变（避免重复入队；结果回执后续投）
            return
        if aimer.pending_change:
            aimer.pending_change = False
            logger.info(
                "[hash-exp] tick seq=%d recover_change=1(aimer) api=retry %s",
                self._exp_seq,
                self._exp_tag(image, sig),
            )
            self._confirm_aimer_change(aimer, image, sig)
            return
        if aimer.baseline is None:
            self._confirm_aimer_change(aimer, image, sig)
            return
        if self._scheme.is_change(sig, aimer.baseline):
            logger.info(
                "[hash-exp] tick seq=%d change=y(aimer) baseline=%s... %s",
                self._exp_seq,
                self._scheme.short_tag(aimer.baseline),
                self._exp_tag(image, sig),
            )
            self._confirm_aimer_change(aimer, image, sig)
            return
        logger.debug(
            "[hash-exp] tick seq=%d change=n(aimer) api=none %s",
            self._exp_seq,
            self._exp_tag(image, sig),
        )

    def _confirm_aimer_change(self, aimer: _AimerState, image: Image.Image, sig: Signature) -> None:
        """变化确认：settle_frames>1 先进入观察；否则直接就绪待投递。"""
        if self._begin_settle_state(aimer, sig):
            return
        aimer.baseline = sig
        aimer.pending_change = False
        aimer.image = image
        aimer.ready = True

    def _begin_settle_state(self, aimer: _AimerState, sig: Signature) -> bool:
        """瞄准器进入稳定观察（settle_frames>1）；返回 True=已拦截调用方。"""
        if self._settle_frames <= 1:
            return False
        aimer.settle_pending = True
        aimer.settle_candidate = sig
        aimer.settle_count = 1
        aimer.settle_refresh_streak = 0
        self._update_multi_settle_callback()
        logger.info(
            "[hash-exp] settle enter(aimer,1/%d) hash=%s...",
            self._settle_frames,
            self._scheme.short_tag(sig),
        )
        return True

    def _advance_settle_state(self, aimer: _AimerState, image: Image.Image, sig: Signature) -> None:
        """瞄准器稳定观察推进（以候选为参照；达标即就绪待投递）。"""
        if self._scheme.is_stable(sig, aimer.settle_candidate):
            aimer.settle_count += 1
            aimer.settle_refresh_streak = 0
            if aimer.settle_count < self._settle_frames:
                logger.info(
                    "[hash-exp] tick seq=%d settle=%d/%d(aimer) match=1 api=hold %s",
                    self._exp_seq,
                    aimer.settle_count,
                    self._settle_frames,
                    self._exp_tag(image, sig),
                )
                return
            logger.info(
                "[hash-exp] tick seq=%d settle=%d/%d(aimer) stable=1 api=next %s",
                self._exp_seq,
                aimer.settle_count,
                self._settle_frames,
                self._exp_tag(image, sig),
            )
            self._clear_settle_state(aimer)
            aimer.baseline = sig
            aimer.image = image
            aimer.ready = True
            return
        aimer.settle_candidate = sig
        aimer.settle_count = 1
        aimer.settle_refresh_streak += 1
        if aimer.settle_refresh_streak == 10:
            logger.warning(
                "[hash-exp] settle 候选已连续刷新 %d 次：疑似像素级噪声/动态背景"
                "导致永不稳定（画面静止后仍每帧不同；单击 A 可强制翻译）",
                aimer.settle_refresh_streak,
            )
        logger.info(
            "[hash-exp] tick seq=%d settle=refresh(aimer) streak=%d api=hold %s",
            self._exp_seq,
            aimer.settle_refresh_streak,
            self._exp_tag(image, sig),
        )

    def _clear_settle_state(self, aimer: _AimerState) -> None:
        """清除单个瞄准器的稳定观察状态（幂等；聚合提示随实际态刷新）。"""
        aimer.settle_pending = False
        aimer.settle_candidate = None
        aimer.settle_count = 0
        aimer.settle_refresh_streak = 0
        self._update_multi_settle_callback()

    def _update_multi_settle_callback(self) -> None:
        """聚合 settle 视觉提示：任一瞄准器观察中 → True；全部退出 → False。"""
        if self._aimers is None:
            return
        active = any(aimer.settle_pending for aimer in self._aimers)
        if active != self._multi_settle_active:
            self._multi_settle_active = active
            if self._settle_callback is not None:
                self._settle_callback(active)

    def _submit_ready_aimers(self) -> None:
        """按创建序投出就绪瞄准器（最多 max_inflight 个在途）。

        投递 pass 消费 ``ready``：先查两级缓存（决议 A7，命中不发 API，
        结果先累积到本轮汇总）；未命中且宿主有空闲槽位则提交 API，最多
        并发 ``max_inflight`` 个；被拒/忙碌保持 ready 等待恢复（回执续投
        或下一 tick）。整轮全部为缓存命中时，本 pass 末尾直接收拢上屏。
        """
        if self._aimers is None:
            return
        for index, aimer in enumerate(self._aimers):
            if not aimer.ready or aimer.in_flight:
                continue
            use_cache = aimer.use_cache
            hit = None
            if use_cache:
                hit = self._cache.lookup(aimer.baseline)
                if hit is None and self._persistent_lookup is not None:
                    hit = self._persistent_lookup(aimer.baseline)
                    if hit is not None:
                        self._cache.put(aimer.baseline, hit)
                        logger.info("遥控器自动化：持久化缓存命中（瞄准器区域），汇总上屏")
            if hit is not None:
                aimer.ready = False
                self._round_results[index] = (aimer.color, str(hit), True)
                continue  # 缓存命中不占在途槽：继续投递下一个就绪瞄准器
            inflight = sum(1 for other in self._aimers if other.in_flight)
            if inflight >= self._max_inflight:
                break  # 并发上限：等待回执续投
            if self._is_busy():
                break  # 宿主在途/抓屏锁：保持 ready 等待恢复（决议 A7）
            if self._submit_aimer(aimer):
                if not use_cache:
                    aimer.use_cache = True  # 重启轮：强制提交成功后才消费一次标记
                continue  # 还有容量则继续投下一个就绪瞄准器
            break  # 提交被拒（宿主忙碌）：保持 ready 等待恢复
        self._check_wave_close()

    def _submit_aimer(self, aimer: _AimerState) -> bool:
        """提交一个就绪瞄准器（受理置在途并记录区域尺寸；被拒保持 ready）。"""
        if self._submit(aimer.target, aimer.image, aimer.baseline):
            aimer.in_flight = True
            aimer.ready = False
            aimer.pending_region = (int(aimer.image.size[0]), int(aimer.image.size[1]))
            logger.info(
                "遥控器自动化：截图已提交翻译（瞄准器区域，签名 %d 格）", len(aimer.baseline)
            )
            return True
        logger.info("遥控器自动化：宿主忙碌拒绝提交（瞄准器区域），保持变化状态等待恢复")
        return False

    def _multi_aimer_for(self, region_index: int | None) -> _AimerState | None:
        """回执路由：region_index 优先，缺失时按唯一在途瞄准器兜底。"""
        if self._aimers is None:
            return None
        if region_index is not None and 0 <= region_index < len(self._aimers):
            return self._aimers[region_index]
        in_flight = [aimer for aimer in self._aimers if aimer.in_flight]
        if len(in_flight) == 1:
            return in_flight[0]
        return None

    def _on_multi_result(
        self,
        aimer: _AimerState,
        signature: Signature | None,
        text: str | None,
        screenshot_id,
        display_text: str | None = None,
        ok: bool | None = None,
    ) -> None:
        """多瞄准器在途回执：清在途、缓存回填、累积本轮结果、回执续投。

        ``display_text`` 由宿主按区域格式化（成功译文/错误占位/无文本占位）；
        为 None 表示该区域本轮不参与汇总（中止/陈旧）。
        """
        aimer.in_flight = False
        region = aimer.pending_region
        aimer.pending_region = None
        if text and signature is not None:
            self._cache.put(signature, text)
            if self._persistent_put is not None:
                width, height = region if region else (None, None)
                self._persistent_put(signature, str(text), width, height, screenshot_id)
                logger.info(
                    "[hash-exp] result ok(aimer) text_len=%d cache_put=memory+db hash=%s...",
                    len(text),
                    self._scheme.short_tag(signature),
                )
            else:
                logger.info(
                    "[hash-exp] result ok(aimer) text_len=%d cache_put=memory hash=%s...",
                    len(text),
                    self._scheme.short_tag(signature),
                )
        else:
            logger.info("[hash-exp] result failed/aborted(aimer) cache_put=none(不污染缓存)")
        index = next(
            (number for number, item in enumerate(self._aimers or []) if item is aimer),
            None,
        )
        if index is not None:
            if display_text is not None:
                self._round_results[index] = (
                    aimer.color,
                    str(display_text),
                    bool(text) if ok is None else bool(ok),
                )
            elif text:
                self._round_results[index] = (aimer.color, str(text), True)
        self._submit_ready_aimers()  # 回执续投：立即填充空闲并发槽
        self._check_wave_close()

    def _check_wave_close(self) -> None:
        """轮次收拢：无在途/无就绪/无待判变/无观察中 → 整轮汇总一次上屏。"""
        if self._aimers is None:
            return
        if any(
            aimer.in_flight or aimer.ready or aimer.pending_change or aimer.settle_pending
            for aimer in self._aimers
        ):
            return
        if not self._round_results:
            self._close_wave()
            return
        segments = [
            (self._round_results[index][0], self._round_results[index][1])
            for index in sorted(self._round_results)
        ]
        failed = any(not self._round_results[index][2] for index in self._round_results)
        self._wave_open = True
        if self._display_batch is not None:
            self._display_batch(segments, True)  # 整轮一次上屏（区域创建序）
        else:
            logger.warning("遥控器自动化多瞄准器未注入 display_batch，跳过汇总上屏")
        self._round_results.clear()
        self._close_wave()
        if self._notify is not None:
            self._notify("翻译失败" if failed else "翻译完成")

    def _close_wave(self) -> None:
        """收拢汇总窗口（下一变化重新清屏）；对单瞄准器机制无副作用。"""
        self._wave_open = False

    def _stop_multi(self) -> None:
        """多瞄准器状态复位（单瞄准器 no-op）：roster/wave/聚合提示清除。"""
        if self._aimers is None:
            return
        self._aimers = None
        self._close_wave()
        if self._multi_settle_active:
            self._multi_settle_active = False
            if self._settle_callback is not None:
                self._settle_callback(False)

    def _stop_cycle(self) -> None:
        """停止周期截图（回到等待点击态）：清变化状态、稳定观察与基准签名。

        在途标记随停止一并放弃（本控制器不再跟踪该请求；迟到回执经
        :meth:`on_translation_result` 清一个已为假的标记，无副作用）——
        否则快捷键模式退出再进入等跨会话场景会残留「本控制器在途」，
        使忙碌分支误跳过变化保持。多瞄准器批量轮随同一入口复位
        （roster/wave/聚合 settle 提示清除）。
        """
        self._running = False
        self._pending_change = False
        self._in_flight = False
        self._pending_region = None
        self._clear_settle()
        self._baseline = None
        self._round_results.clear()
        self._stop_multi()
        self._generation += 1
        if self._timer is not None:
            self._timer.stop()

    # ---- 宿主回执与生命周期 ---------------------------------------------------------

    def on_translation_result(
        self,
        signature: Signature | None,
        text: str | None,
        screenshot_id: int | None = None,
        region_index: int | None = None,
        display_text: str | None = None,
        ok: bool | None = None,
    ) -> None:
        """宿主回传自动化翻译结果（主线程）：成功回填缓存，并清除在途标记。

        中止/失败传 ``text=None``：不污染缓存；在途标记无论成败都必须清除，
        否则忙碌分支会永久跳过变化判定（自动化停在「在途」态）。

        成功且持久化写入回调已注入时,同步写入数据库缓存(空译文由存储
        层准入拒绝;``screenshot_id`` 为宿主落库 game_screenshot 的溯源 id,
        可为 None；写入失败由存储层降级记日志，不影响上屏与内存缓存）。

        多瞄准器批量轮（``_aimers`` 非空）先于单值机制分流；并发下按
        ``region_index`` 路由（缺失时仅唯一在途瞄准器可兜底）。
        ``display_text`` 为宿主格式化的区域文案（成功译文/错误占位），
        None = 本轮该区域不参与汇总；``ok`` 用于决定整轮标题。
        """
        aimer = self._multi_aimer_for(region_index)
        if aimer is not None:
            self._on_multi_result(aimer, signature, text, screenshot_id, display_text, ok)
            return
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
                    self._scheme.short_tag(signature),
                )
            else:
                logger.info(
                    "[hash-exp] result ok text_len=%d cache_put=memory hash=%s...",
                    len(text),
                    self._scheme.short_tag(signature),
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
