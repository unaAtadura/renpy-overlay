"""遥控器自动化控制器的离线验证:纯函数 + stub 注入,不构造真实 QWidget。

覆盖(experiment 精确哈希语义):像素精确哈希(同像素同哈希、噪点/单像素
差必不同、mode+尺寸参与哈希)、RemoteAutoCache 循环队列(尾插/满淘汰队首/
精确命中移尾)、控制器状态机(开启前提提示、A 点击首轮/重启轮、周期变化
判定、忙碌挂起与恢复、本控制器在途不置挂起、B 离开/换区/目标销毁停止、
菜单关闭保留单击语义、隐藏遥控器不停自动化、快捷键模式退出复位、宿主
拒受保持挂起、结果回执清在途并回填缓存、装填期提示框压制、注入契约
fail-fast);以及宿主侧「成功即落库」(stub ScreenshotStore:成功恰写一条,
失败/中止/忙碌被拒/缓存命中零写入,store 降级/抛错不影响上屏与在途回执)。

真实截图 / win32api / QTimer 均经构造注入替身；图像用 Pillow 现场生成；
视觉 API 用 monkeypatch 替换（命中/中止用例一旦被调用即失败）。
"""

from __future__ import annotations

import queue
import random
import threading
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw, ImageFont

from renpy_overlay.screenshot.remote_automation import (
    CACHE_PRUNE_CANDIDATE_FRACTION,
    CACHE_PRUNE_WATERMARK_RATIO,
    EXACT_HASH_SCHEME,
    MSG_NEED_HOTKEY_MODE,
    PERCEPTUAL_GRID_SCHEME,
    REMOTE_AUTO_OFF_TEXT,
    REMOTE_AUTO_ON_TEXT,
    REMOTE_HIDE_TEXT,
    REMOTE_SHOW_TEXT,
    SIGNATURE_CACHE_HIT_RATIO,
    SIGNATURE_CACHE_INFORMATIVE_SPREAD,
    SIGNATURE_CACHE_PRESCREEN_TOLERANCE,
    SIGNATURE_CHANGE_RATIO,
    SIGNATURE_SIZE,
    RemoteAutoCache,
    RemoteAutomationController,
    exact_signature,
    grid_signature,
    region_means,
    signature_change_ratio,
    signature_is_informative,
    signature_means,
    signature_scheme_for_algo,
    signature_to_bytes,
    signatures_match_for_cache,
    signatures_similar,
)
from renpy_overlay.stream import screenshot_flow as flow_module
from renpy_overlay.stream.api_lanes import DOMAIN_REMOTE_AUTO, ApiLaneRegistry, LaneTicket
from renpy_overlay.stream.screenshot_flow import ScreenshotFlowMixin

# ---- 图像替身：确定性生成的测试画面 -------------------------------------------------


def _solid_image(color: int, size: tuple[int, int] = (64, 48)) -> Image.Image:
    """恒色图（所有格子灰度一致，作「空白画面」基准）。"""
    return Image.new("RGB", size, (color, color, color))


def _gradient_image(offset: int = 0, size: tuple[int, int] = (64, 48)) -> Image.Image:
    """水平渐变 + 行偏移的「有内容画面」。"""
    image = Image.new("L", size)
    image.putdata([(x * 4 + y + offset) % 256 for y in range(size[1]) for x in range(size[0])])
    return image.convert("RGB")


def _noisy_variant(image: Image.Image, seed: int = 7, noise_pixels: int = 6) -> Image.Image:
    """在副本上扰动少量像素亮度（模拟屏幕噪点，人眼难感知的变化）。"""
    rng = random.Random(seed)
    variant = image.copy()
    data = list(variant.getdata())
    for _ in range(noise_pixels):
        index = rng.randrange(len(data))
        r, g, b = data[index]
        delta = 10 if index % 2 == 0 else -10
        data[index] = (
            max(0, min(255, r + delta)),
            max(0, min(255, g + delta)),
            max(0, min(255, b + delta)),
        )
    variant.putdata(data)
    return variant


#: 字幕字体（测试套件本就依赖 Windows：win32api 为顶层依赖）
_SUBTITLE_FONT = ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", 30)


def _subtitle_frame(text: str) -> Image.Image:
    """真实漏检场景的等比例构造：1878x288 大横条 + 左上角白字黑边字幕。

    对应 screenshot.db 样本 11/12（背景完全相同、仅字幕文本不同，
    字幕占画面面积极小——64bit dHash 在该场景距离仅 0~1 而漏检）。
    """
    image = Image.new("RGB", (1878, 288), (150, 148, 145))
    draw = ImageDraw.Draw(image)
    draw.rectangle([900, 60, 1500, 288], fill=(40, 38, 40))  # 静态深色前景
    draw.ellipse([60, 120, 420, 288], fill=(210, 206, 198))  # 静态浅色前景
    draw.text(
        (55, 40),
        text,
        fill=(255, 255, 255),
        font=_SUBTITLE_FONT,
        stroke_width=2,
        stroke_fill=(0, 0, 0),
    )
    return image


# ---- 像素精确哈希(纯函数) ------------------------------------------------------


def test_exact_signature_deterministic_and_size_prefix():
    """同像素必同哈希;mode/尺寸参与哈希(跨尺寸/跨模式不碰撞)。"""
    assert exact_signature(_gradient_image()) == exact_signature(_gradient_image())
    assert exact_signature(_gradient_image()) != exact_signature(
        _gradient_image(size=(48, 64))
    )  # 尺寸参与哈希
    rgb = _gradient_image()
    gray = rgb.convert("L")  # 同像素内容、不同 mode:字节流不同必不同哈希
    assert exact_signature(rgb) != exact_signature(gray)


def test_exact_signature_noise_changes_hash():
    """实验语义反转:轻微噪点(人眼难感知)也必产生不同哈希(不再容忍)。"""
    base = _subtitle_frame("Fata Morgana.")
    assert exact_signature(base) != exact_signature(_noisy_variant(base))


def test_exact_signature_different_content_differs():
    assert exact_signature(_gradient_image()) != exact_signature(_solid_image(200))


def test_exact_signature_detects_subtitle_change_in_large_region():
    """回归(真实漏检样本场景):大横条区域仅角部字幕变化必判变化。

    dev 感知签名曾以此场景校准阈值(64bit dHash 距离仅 1 而漏检);
    精确哈希下任何像素差异都直接体现为哈希不同,同帧重绘(背景/字幕
    全同)才判同。
    """
    first = exact_signature(_subtitle_frame("Fata Morgana."))
    second = exact_signature(
        _subtitle_frame(
            "*chuckles* Sounds cool, but no way in hell I'm calling you that all the time."
        )
    )
    assert first != second
    # 同帧重绘(背景/字幕全同)必须判为同一画面
    assert first == exact_signature(_subtitle_frame("Fata Morgana."))


# ---- 签名算法策略(双方案并存;remote_signature_algo 分派) -------------------------


def test_scheme_dispatch_types_and_semantics():
    """精确/感知策略分派语义:哈希 str vs 网格 tuple;严格相等 vs 阈值相似。"""
    base = _subtitle_frame("Fata Morgana.")
    noisy = _noisy_variant(base)
    # 长文本字幕变化(与 test_grid_signature_detects_subtitle_change_in_large_region
    # 同源):短句间变化格占比可能不足阈值——这正是感知方案已知局限(实验实测
    # dev 漏检 2 次),精确方案无此问题
    other = _subtitle_frame(
        "*chuckles* Sounds cool, but no way in hell I'm calling you that all the time."
    )
    exact, perceptual = EXACT_HASH_SCHEME, PERCEPTUAL_GRID_SCHEME
    # signature_for:类型与等价性
    assert isinstance(exact.signature_for(base), str)
    assert isinstance(perceptual.signature_for(base), tuple)
    assert perceptual.signature_for(base) == grid_signature(base)
    # 判变:精确下噪点即变化;感知下噪点无变化、内容变化有
    assert exact.is_change(exact.signature_for(base), exact.signature_for(noisy))
    assert not perceptual.is_change(perceptual.signature_for(base), perceptual.signature_for(noisy))
    assert perceptual.is_change(perceptual.signature_for(base), perceptual.signature_for(other))
    # 稳定确认与内存命中同向(宁漏命中不误命中)
    assert perceptual.is_stable(perceptual.signature_for(noisy), perceptual.signature_for(base))
    assert not exact.is_stable(exact.signature_for(noisy), exact.signature_for(base))
    assert perceptual.cache_hit(perceptual.signature_for(base), perceptual.signature_for(noisy))
    assert not exact.cache_hit(exact.signature_for(base), exact.signature_for(noisy))


def test_signature_scheme_for_algo_fallback():
    """非法/未实现算法降级回精确哈希(与 config 层校验双保险,绝不静默走错算法)。"""
    assert signature_scheme_for_algo(1) is EXACT_HASH_SCHEME
    assert signature_scheme_for_algo(2) is PERCEPTUAL_GRID_SCHEME
    for bad in (0, 3, -1, 1.5, "2", True, None):
        assert signature_scheme_for_algo(bad) is EXACT_HASH_SCHEME, f"{bad!r} 应回退"


def test_signature_serialization_dispatch():
    """序列化/means 按类型分派:hex→32B digest(means=None);网格→512B(+8 区均值)。"""
    exact = exact_signature(_gradient_image())
    perceptual = grid_signature(_gradient_image())
    assert len(signature_to_bytes(exact)) == 32
    assert signature_to_bytes(exact) == bytes.fromhex(exact)
    assert len(signature_to_bytes(perceptual)) == 512
    assert signature_to_bytes(perceptual) == bytes(perceptual)
    assert signature_means(exact) is None
    assert signature_means(perceptual) == region_means(perceptual)


# ---- 感知签名纯函数(算法 2;dev 基线恢复) --------------------------------------


def test_grid_signature_deterministic_and_uniform():
    assert grid_signature(_gradient_image()) == grid_signature(_gradient_image())
    assert grid_signature(_solid_image(128)) == tuple(
        [128] * (SIGNATURE_SIZE[0] * SIGNATURE_SIZE[1])
    )


def test_grid_signature_tolerates_tiny_noise():
    """感知方案设计目标:轻微噪点(人眼难感知)判为同一画面(精确方案语义相反)。"""
    base = _subtitle_frame("Fata Morgana.")
    assert signatures_similar(grid_signature(base), grid_signature(_noisy_variant(base)))


def test_signature_change_ratio_and_thresholds():
    """占比判据边界(合成签名,不依赖图像渲染)。"""
    base = tuple([100] * 512)

    def perturbed(cells: int, delta: int = 30) -> tuple[int, ...]:
        signature = list(base)
        for index in range(cells):
            signature[index] += delta
        return tuple(signature)

    assert signature_change_ratio(base, base) == 0.0
    assert signature_change_ratio(base, tuple([200] * 512)) == 1.0
    assert signature_change_ratio(base, base[:256]) == 1.0  # 长度不一致保守判变化
    # 8/512 = 1.56% ≥ 1.5% 判变阈值 → 变化;7/512 ≈ 1.37% → 无变化
    assert not signatures_similar(base, perturbed(8))
    assert signatures_similar(base, perturbed(7))


def test_signatures_match_for_cache_zero_tolerance():
    """感知方案持久化命中:逐格差恰 8 命中、恰 9 不命中(与判变阈值完全解耦)。"""
    base = tuple([100] * 512)
    at_threshold = tuple(v + 8 for v in base)  # 全部格 |Δ|=8:不超阈
    over_threshold = tuple(v + 9 for v in base)  # 全部格 |Δ|=9:全超阈
    assert signatures_match_for_cache(base, at_threshold) is True
    assert signatures_match_for_cache(base, over_threshold) is False
    assert signatures_match_for_cache(base, base) is True
    assert signatures_match_for_cache(base, base[:256]) is False  # 长度不一致保守不命中


def test_region_means_partition_order_and_uniform():
    """分区顺序:上排四区(区 0-3)后下排四区(区 4-7);恒色签名各区等于该色。"""
    uniform = tuple([128] * 512)
    assert region_means(uniform) == (128,) * 8
    segmented = tuple(((y // 8) * 4 + (x // 8)) * 10 for y in range(16) for x in range(32))
    assert region_means(segmented) == tuple(k * 10 for k in range(8))


def test_region_means_prescreen_is_lossless_for_matches():
    """无损性正向:零超阈命中对的全部区均值差 ≤ 预筛阈值(不会被误排斥)。"""
    rng = random.Random(2026)
    for _ in range(32):
        base = tuple(rng.randrange(0, 256) for _ in range(512))
        near = tuple(max(0, min(255, v + rng.randint(-8, 8))) for v in base)
        assert signatures_match_for_cache(base, near)
        for a_mean, b_mean in zip(region_means(base), region_means(near), strict=True):
            assert abs(a_mean - b_mean) <= SIGNATURE_CACHE_PRESCREEN_TOLERANCE


def test_region_means_prescreen_excludes_distant_pairs():
    """无损性逆否:区均值差超预筛阈值的对必然不命中(排除是安全的)。"""
    blank = tuple([10] * 512)
    bright = tuple([250] * 512)
    for a_mean, b_mean in zip(region_means(blank), region_means(bright), strict=True):
        assert abs(a_mean - b_mean) > SIGNATURE_CACHE_PRESCREEN_TOLERANCE
    assert not signatures_match_for_cache(blank, bright)


def test_signature_is_informative_boundaries():
    """信息量护栏(仅感知方案写入准入):极差恰阈值可写、低一档拒写。"""
    informative = tuple([100] * 256 + [100 + SIGNATURE_CACHE_INFORMATIVE_SPREAD] * 256)
    barely_blank = tuple([100] * 256 + [100 + SIGNATURE_CACHE_INFORMATIVE_SPREAD - 1] * 256)
    assert signature_is_informative(informative)
    assert not signature_is_informative(barely_blank)
    assert not signature_is_informative(tuple([128] * 512))
    assert not signature_is_informative(())


def test_cache_hit_ratio_is_stricter_than_change_ratio():
    """感知方案:命中阈值(0.0)必须严格严于判变阈值(0.015)。"""
    assert SIGNATURE_CACHE_HIT_RATIO < SIGNATURE_CHANGE_RATIO


# ---- 持久化缓存纯函数:序列化 / 水位淘汰常量 --------------------------------------


def test_signature_bytes_roundtrip():
    """序列化往返无损:64 字符 hex → 32 字节 digest → hex 完全还原。"""
    signature = exact_signature(_gradient_image())
    payload = signature_to_bytes(signature)
    assert len(payload) == 32  # SHA-256 digest
    assert payload.hex() == signature


def test_cache_prune_constants_in_range():
    """水位与冷端候选比例的取值约束:水位 0<ratio<1、候选 0<ratio<=1。"""
    assert 0 < CACHE_PRUNE_WATERMARK_RATIO < 1
    assert 0 < CACHE_PRUNE_CANDIDATE_FRACTION <= 1


# ---- RemoteAutoCache：循环队列语义 -------------------------------------------------

#: 测试签名常量:恒色画面精确哈希,两两互不相同(恒色像素不同必不同哈希)
_SIG_A = exact_signature(_solid_image(100))
_SIG_B = exact_signature(_solid_image(200))
_SIG_C = exact_signature(_solid_image(50))
_SIG_D = exact_signature(_solid_image(0))


def test_cache_put_lookup_and_capacity_eviction():
    cache = RemoteAutoCache(2)
    cache.put(_SIG_A, "最早")
    cache.put(_SIG_B, "次新")
    assert len(cache) == 2
    cache.put(_SIG_C, "最新")  # 满：淘汰队首
    assert len(cache) == 2
    assert cache.lookup(_SIG_A) is None  # 最早的已被顶掉
    assert cache.lookup(_SIG_C) == "最新"


def test_cache_clear_drops_all_entries():
    """截图提示词 profile 变更：内存缓存整表清空，旧语言译文不再命中。"""
    cache = RemoteAutoCache(3)
    cache.put(_SIG_A, "A")
    cache.clear()
    assert len(cache) == 0
    assert cache.lookup(_SIG_A) is None


def test_cache_lookup_hit_moves_entry_to_tail():
    cache = RemoteAutoCache(3)
    cache.put(_SIG_A, "A")
    cache.put(_SIG_B, "B")
    cache.put(_SIG_C, "C")
    assert cache.lookup(_SIG_A) == "A"  # 命中移尾
    cache.put(_SIG_D, "D")  # 满淘汰队首（应为 B 而非刚命中的 A）
    assert cache.lookup(_SIG_B) is None
    assert cache.lookup(_SIG_A) == "A"


def test_cache_lookup_requires_exact_match():
    """实验语义反转:近似哈希(感知签名时代的单格超阈变体)不命中。"""
    cache = RemoteAutoCache(2)
    cache.put(_SIG_A, "A")
    assert cache.lookup(_SIG_A) == "A"  # 完全一致才命中
    variant = _SIG_A[:-1] + ("0" if _SIG_A[-1] != "0" else "1")
    assert cache.lookup(variant) is None  # 任一 hex 位不同都不命中


def test_cache_lookup_miss_returns_none_and_capacity_one():
    cache = RemoteAutoCache(3)
    assert cache.lookup(_SIG_A) is None
    tiny = RemoteAutoCache(1)
    tiny.put(_SIG_A, "旧")
    tiny.put(_SIG_B, "新")
    assert len(tiny) == 1
    assert tiny.lookup(_SIG_B) == "新"


# ---- 控制器测试替身 -----------------------------------------------------------------


class _StubTimer:
    """QTimer 替身：记录启动/停止与间隔，on_tick 由测试手动触发。"""

    def __init__(self) -> None:
        self.interval_ms: int | None = None
        self.on_tick = None
        self.started = 0
        self.running = False

    def start(self) -> None:
        self.started += 1
        self.running = True

    def stop(self) -> None:
        self.running = False


class _StubWindow:
    """装填目标（截图窗口）替身：仅作对象标识与 bbox 记录。"""

    def __init__(self, name: str) -> None:
        self.name = name


class _Harness:
    """控制器 + 全套注入记录器（提交/上屏/提示/压制/显隐/截图/计时器）。"""

    def __init__(self, submit_ok: bool = True) -> None:
        self.timer = _StubTimer()
        self.windows = True  # has_windows 返回值
        self.busy = False
        self.submit_ok = submit_ok
        self.windows_hidden = False
        self.fail_bbox = False
        self.fail_capture = False
        self.image: Image.Image = _gradient_image()
        self.notified: list[str] = []
        self.displayed: list[str] = []
        self.submitted: list[tuple[object, int]] = []
        self.frames: list[tuple[object, bool]] = []
        self.arm_hides = 0  # 抓屏前隐藏瞄准器 B 的调用次数（修订 A4 决议）
        self.controller = RemoteAutomationController(
            interval=0.5,
            cache_size=3,
            has_windows=lambda: self.windows,
            is_busy=lambda: self.busy,
            display=self.displayed.append,
            submit=self._submit,
            notify=self.notified.append,
            suppress_frame=lambda window, suppressed: self.frames.append((window, suppressed)),
            get_windows_hidden=lambda: self.windows_hidden,
            set_windows_hidden=self._set_windows_hidden,
            hide_arm_before_capture=self._record_arm_hide,
            bbox_provider=self._bbox,
            capture_fn=self._capture,
            timer_factory=self._make_timer,
        )

    def _record_arm_hide(self) -> None:
        self.arm_hides += 1

    def _submit(self, window, image, hash_value: int) -> bool:
        if not self.submit_ok:
            return False
        self.submitted.append((window, hash_value))
        return True

    def _set_windows_hidden(self, value: bool) -> None:
        self.windows_hidden = value

    def _bbox(self, window):
        if self.fail_bbox:
            raise RuntimeError("window gone")
        return (0, 0, 100, 100)

    def _capture(self, bbox) -> Image.Image:
        if self.fail_capture:
            raise RuntimeError("capture failed")
        return self.image

    def _make_timer(self, interval_ms: int, on_tick) -> _StubTimer:
        self.timer.interval_ms = interval_ms
        self.timer.on_tick = on_tick
        return self.timer

    def tick(self) -> None:
        self.timer.on_tick()

    def finish_flight(self) -> None:
        """以当前唯一在途提交的结果回执清除在途标记（默认成功译文）。"""
        window, hash_value = self.submitted[-1]
        self.controller.on_translation_result(hash_value, "译文")


# ---- 菜单文案与开启前提（用户决议 A3） ----------------------------------------------


def test_menu_text_constants():
    assert REMOTE_AUTO_OFF_TEXT == "遥控器自动化: 关"
    assert REMOTE_AUTO_ON_TEXT == "遥控器自动化: 开"
    assert REMOTE_HIDE_TEXT == "隐藏遥控器"
    assert REMOTE_SHOW_TEXT == "显示遥控器"


def test_constructor_rejects_non_callable_injection():
    """注入契约回归：宿主误传 property 取值（bool）时构造期即报错。

    背景：曾因 stream_window 组装处传 windows_created（property 取值）而非
    lambda，菜单点击「遥控器自动化」时抛 TypeError（'bool' object is not
    callable）。构造期 fail-fast 后此类装配错误在启动即暴露。
    """
    callbacks = dict(
        is_busy=lambda: False,
        display=lambda text: None,
        submit=lambda window, image, hash_value: True,
        notify=lambda text: None,
        suppress_frame=lambda window, suppressed: None,
        get_windows_hidden=lambda: False,
        set_windows_hidden=lambda value: None,
    )
    with pytest.raises(TypeError, match="has_windows"):
        RemoteAutomationController(0.5, 3, has_windows=False, **callbacks)


def test_enable_without_windows_notifies_and_stays_off():
    h = _Harness()
    h.windows = False  # 快捷键模式未开启（A/B 未生成）
    h.controller.toggle_automation()
    assert not h.controller.enabled
    assert h.notified == [MSG_NEED_HOTKEY_MODE]
    assert MSG_NEED_HOTKEY_MODE == "请先开启快捷键模式"


def test_enable_activates_capability_without_cycle():
    h = _Harness()
    h.controller.toggle_automation()
    assert h.controller.enabled
    assert not h.timer.running  # 不启动周期：等待 A 单击


# ---- A 单击：首轮 / 重启轮（用户决议 A5） -------------------------------------------


def test_first_click_submits_and_starts_cycle():
    h = _Harness()
    h.controller.toggle_automation()
    window = _StubWindow("w")
    h.controller.on_trigger_clicked(window)
    assert len(h.submitted) == 1
    assert h.submitted[0][0] is window
    assert h.timer.running
    assert h.timer.interval_ms == 500


def test_first_click_cache_hit_displays_without_api():
    h = _Harness()
    h.controller.toggle_automation()
    signature_a = exact_signature(h.image)
    h.controller.on_translation_result(signature_a, "预存译文")  # 预填缓存
    h.controller.on_trigger_clicked(_StubWindow("w"))
    assert h.displayed == ["预存译文"]  # 命中直接上屏
    assert h.submitted == []  # 不发 API
    assert h.timer.running  # 仍进入自动状态


def test_click_during_auto_restarts_round_and_keeps_cycle():
    h = _Harness()
    h.controller.toggle_automation()
    window = _StubWindow("w")
    h.controller.on_trigger_clicked(window)
    h.finish_flight()
    h.image = _gradient_image(offset=40)
    h.controller.on_trigger_clicked(window)  # auto 中点击 A = 重启一轮
    assert len(h.submitted) == 2
    assert h.timer.running  # 周期继续
    h.tick()  # 与重启基准相同：不再提交
    assert len(h.submitted) == 2


# ---- 周期 tick：变化判定 / 缓存命中 / 忙碌挂起（决议 A7） ----------------------------


def test_tick_without_change_does_not_resubmit():
    h = _Harness()
    h.controller.toggle_automation()
    h.controller.on_trigger_clicked(_StubWindow("w"))
    h.finish_flight()
    h.tick()  # 同一画面
    assert len(h.submitted) == 1


def test_tick_change_submits_and_updates_baseline():
    h = _Harness()
    h.controller.toggle_automation()
    h.controller.on_trigger_clicked(_StubWindow("w"))
    h.finish_flight()
    h.image = _gradient_image(offset=40)  # 画面变化
    h.tick()
    assert len(h.submitted) == 2
    h.tick()  # 与新基准相同
    assert len(h.submitted) == 2


def test_single_aimer_waits_for_receipt_even_if_host_has_capacity():
    """单瞄准器路径只允许一个在途：宿主按容量判定空闲时也不得重复提交。"""
    h = _Harness()
    h.busy = False  # 模拟宿主 screenshot_api_concurrency > 1
    h.controller.toggle_automation()
    h.controller.on_trigger_clicked(_StubWindow("w"))
    assert len(h.submitted) == 1
    h.image = _gradient_image(offset=40)
    h.tick()  # 在途期间画面继续变化
    assert len(h.submitted) == 1, "回执前不得重复提交"
    h.finish_flight()
    h.image = _gradient_image(offset=80)
    h.tick()
    assert len(h.submitted) == 2, "回执后恢复提交"


def test_cache_hit_on_return_to_previous_content():
    h = _Harness()
    h.controller.toggle_automation()
    h.controller.on_trigger_clicked(_StubWindow("w"))
    h.controller.on_translation_result(h.submitted[-1][1], "A 的译文")
    h.image = _gradient_image(offset=40)  # → B
    h.tick()
    h.controller.on_translation_result(h.submitted[-1][1], "B 的译文")
    h.image = _gradient_image()  # → 回到 A
    h.tick()
    assert h.displayed == ["A 的译文"]  # 命中缓存直接上屏
    assert len(h.submitted) == 2  # 不发 API


def test_busy_tick_keeps_pending_and_recovers_on_next_tick():
    h = _Harness()
    h.controller.toggle_automation()
    h.controller.on_trigger_clicked(_StubWindow("w"))
    h.finish_flight()
    h.busy = True  # 他人占用在途（如手动翻译/识曲/对话）
    h.image = _gradient_image(offset=40)
    h.tick()
    assert len(h.submitted) == 1  # 忙碌：保持变化状态不提交
    h.busy = False
    h.tick()  # 恢复分支：先查缓存（未命中）→ 提交
    assert len(h.submitted) == 2


def test_own_flight_does_not_mark_pending():
    h = _Harness()
    h.controller.toggle_automation()
    h.controller.on_trigger_clicked(_StubWindow("w"))  # 本控制器在途（未回执）
    h.busy = True  # 忙碌源于自己的在途请求
    h.image = _gradient_image(offset=40)
    h.tick()
    assert len(h.submitted) == 1  # 不重复提交、也不置恢复挂起
    h.controller.on_translation_result(h.submitted[0][1], "译文")
    h.busy = False
    h.tick()  # 回执后正常与基准比较：检测到变化 → 提交
    assert len(h.submitted) == 2


def test_submit_rejected_keeps_pending_for_retry():
    h = _Harness(submit_ok=False)
    h.controller.toggle_automation()
    h.controller.on_trigger_clicked(_StubWindow("w"))  # 首轮提交被宿主拒绝
    assert h.submitted == []
    h.submit_ok = True
    h.tick()  # 恢复分支重试
    assert len(h.submitted) == 1


def test_failed_result_not_cached_and_in_flight_cleared():
    h = _Harness()
    h.controller.toggle_automation()
    h.controller.on_trigger_clicked(_StubWindow("w"))
    h.controller.on_translation_result(h.submitted[0][1], None)  # 失败回执
    assert len(h.controller._cache) == 0  # 失败不污染缓存
    h.image = _gradient_image(offset=40)
    h.tick()  # 在途已清：变化正常进入提交路径
    assert len(h.submitted) == 2


def test_abort_receipt_clears_in_flight_so_busy_tick_holds_change():
    """中止回执（text=None）清除在途：之后的宿主忙碌仍能保持变化状态。

    在途残留在忙碌分支会被误判为「本控制器自己的请求」，跳过
    ``pending_change`` 置位，失效一次画面变化。
    """
    h = _Harness()
    h.controller.toggle_automation()
    h.controller.on_trigger_clicked(_StubWindow("w"))
    h.controller.on_translation_result(h.submitted[0][1], None)  # 中止回执
    h.busy = True  # 外部忙碌（非本控制器在途）
    h.image = _gradient_image(offset=40)
    h.tick()
    assert h.controller._pending_change is True  # 变化状态被保持
    h.busy = False
    h.tick()  # 恢复分支：提交第二轮
    assert len(h.submitted) == 2


# ---- B 装填变化：停止 / 目标失效 / 提示框压制 ----------------------------------------


def test_armed_leave_stops_cycle_and_waits_for_click():
    h = _Harness()
    h.controller.toggle_automation()
    window = _StubWindow("w")
    h.controller.on_trigger_clicked(window)
    h.finish_flight()
    h.controller.on_armed_changed(None)  # B 离开截图区域
    assert not h.timer.running
    h.image = _gradient_image(offset=40)
    h.tick()  # 停止后周期不再工作
    assert len(h.submitted) == 1
    h.controller.on_armed_changed(window)  # B 重新进入
    h.controller.on_trigger_clicked(window)  # 等待再次点击启动第一轮
    assert h.timer.running
    assert len(h.submitted) == 2


def test_armed_switch_to_other_window_stops_cycle():
    h = _Harness()
    h.controller.toggle_automation()
    h.controller.on_trigger_clicked(_StubWindow("1"))
    h.controller.on_armed_changed(_StubWindow("2"))  # 捕获新的截图区域
    assert not h.timer.running


def test_armed_target_destroyed_stops_cycle_safely():
    h = _Harness()
    h.controller.toggle_automation()
    h.controller.on_trigger_clicked(_StubWindow("w"))
    h.fail_bbox = True  # 装填目标窗口销毁（GetWindowRect 失败）
    h.tick()
    assert not h.timer.running


def test_capture_failure_keeps_cycle_for_retry():
    h = _Harness()
    h.controller.toggle_automation()
    h.controller.on_trigger_clicked(_StubWindow("w"))
    h.finish_flight()
    h.fail_capture = True
    h.tick()
    assert h.timer.running  # 普通抓屏失败：保持周期
    h.fail_capture = False
    h.tick()
    assert h.timer.running


def test_armed_suppresses_frame_only_when_enabled():
    h = _Harness()
    window = _StubWindow("w")
    h.controller.on_armed_changed(window)  # 未开启：不压制提示框
    assert h.frames == []
    h.controller.toggle_automation()  # 开启时 B 已装填：同步压制（隐藏）
    assert h.frames == [(window, True)]
    h.controller.on_armed_changed(window)  # 同一目标重复通知：无事件
    assert h.frames == [(window, True)]
    h.controller.on_armed_changed(None)  # 离开：解除压制，恢复显示
    assert h.frames == [(window, True), (window, False)]


# ---- 菜单关闭 / 隐藏遥控器 / 生命周期 -------------------------------------------------


def test_disable_stops_cycle_and_keeps_state_for_manual():
    h = _Harness()
    h.controller.toggle_automation()
    h.controller.on_trigger_clicked(_StubWindow("w"))
    h.finish_flight()
    h.controller.toggle_automation()  # 菜单关闭
    assert not h.controller.enabled
    assert not h.timer.running
    h.controller.on_trigger_clicked(_StubWindow("w"))  # 关闭后 A 单击不再被接管
    assert len(h.submitted) == 1


def test_disable_restores_suppressed_frame():
    h = _Harness()
    h.controller.toggle_automation()
    window = _StubWindow("w")
    h.controller.on_armed_changed(window)
    h.controller.toggle_automation()
    assert h.frames[-1] == (window, False)  # 关闭自动化：解除压制（恢复显示）


def test_toggle_remote_hidden_flips_user_state():
    h = _Harness()
    assert h.controller.remote_hidden is False
    h.controller.toggle_remote_hidden()
    assert h.windows_hidden is True
    assert h.controller.remote_hidden is True
    h.controller.toggle_remote_hidden()
    assert h.windows_hidden is False


def test_remote_hidden_does_not_stop_automation():
    h = _Harness()
    h.controller.toggle_automation()
    h.controller.on_trigger_clicked(_StubWindow("w"))
    h.controller.toggle_remote_hidden()  # 决议 A6：隐藏不停止自动化
    assert h.timer.running


def test_hotkey_mode_off_resets_automation():
    h = _Harness()
    h.controller.toggle_automation()
    h.controller.on_trigger_clicked(_StubWindow("w"))
    h.controller.on_hotkey_mode_changed(False)
    assert not h.controller.enabled
    assert not h.timer.running
    h.controller.on_trigger_clicked(_StubWindow("w"))  # 复位后单击不再被接管
    assert len(h.submitted) == 1


def test_shutdown_stops_and_resets():
    h = _Harness()
    h.controller.toggle_automation()
    h.controller.on_trigger_clicked(_StubWindow("w"))
    h.controller.shutdown()
    assert not h.controller.enabled
    assert not h.timer.running
    h.controller.shutdown()  # 幂等
    assert not h.timer.running


# ---- 宿主侧「成功即落库」（ScreenshotFlowMixin + stub ScreenshotStore） -------------
#
# 需求：自动化翻译成功即入库（与手动截图翻译同规则）；失败/中止/忙碌被拒/
# 缓存命中一律零写入；store 降级/抛错只降级（上屏与在途回执不受影响）。


class _StubStore:
    """ScreenshotStore 替身：记录成功写入；fail=降级返回 None，explode=抛异常。"""

    def __init__(self, fail: bool = False, explode: bool = False) -> None:
        self.fail = fail
        self.explode = explode
        self.inserts: list[dict] = []

    def insert(
        self, ts: int, ocr_text: str, img_original: bytes, img_thumbnail: bytes
    ) -> int | None:
        if self.explode:
            raise RuntimeError("db exploded")
        if not self.fail:
            self.inserts.append(
                {
                    "ts": ts,
                    "ocr_text": ocr_text,
                    "img_original": img_original,
                    "img_thumbnail": img_thumbnail,
                }
            )
        return None if self.fail else len(self.inserts)


class _StubAutomation:
    """RemoteAutomationController 替身：记录在途回执（签名, 译文）与溯源 id。"""

    def __init__(self) -> None:
        self.results: list[tuple[object, str | None]] = []
        self.screenshot_ids: list[int | None] = []
        self.region_indices: list[int | None] = []
        self.generation = 0
        self.multi_active = False

    def region_index_for(self, window):
        return None

    def on_translation_result(
        self,
        signature: object,
        text: str | None,
        screenshot_id: int | None = None,
        region_index: int | None = None,
        display_text: str | None = None,
        ok: bool | None = None,
    ) -> None:
        self.results.append((signature, text))
        self.screenshot_ids.append(screenshot_id)
        self.region_indices.append(region_index)


class _AutoHost(ScreenshotFlowMixin):
    """最小宿主替身：仅自动化提交/收尾路径依赖的属性与方法（不建 QWidget）。"""

    def __init__(self, store: _StubStore | None) -> None:
        self._closed = False
        self._lanes = ApiLaneRegistry(capacities={DOMAIN_REMOTE_AUTO: 3})
        self._lane_stops: dict = {}
        self._content_epoch = 0
        self._capture_in_progress = False
        self._config = SimpleNamespace(
            screenshot_compress_percent=50, remote_auto_store_enable=False
        )
        self._queue = queue.Queue()
        self._screenshot_store = store
        self._remote_automation = _StubAutomation()
        self.displayed: list[str] = []
        self.titles: list[str] = []

    def _start_lane(self, domain):
        ticket = self._lanes.acquire(domain)
        if ticket is None:
            return None
        stop = threading.Event()
        self._lane_stops[ticket] = stop
        return ticket, stop

    def _finish_lane(self, ticket) -> None:
        self._lane_stops.pop(ticket, None)
        self._lanes.release(ticket)

    def _display_text(self, text: str) -> None:
        self.displayed.append(text)

    def _update_title(self, text: str) -> None:
        self.titles.append(text)

    def worker_result(self) -> dict:
        """取走 worker 入队的一条回执（payload 部分）。"""
        return self._queue.get(timeout=5)[1]


_AUTO_SIG = exact_signature(_gradient_image())


def _done_item(**overrides: object) -> dict:
    """worker 成功回执的默认形态（可按用例覆盖字段）。"""
    item = {
        "seq": 1,
        "signature": _AUTO_SIG,
        "text": "自动化译文",
        "aborted": False,
        "error": None,
        "original_jpeg": b"\xff\xd8original",
        "thumb_jpeg": b"\xff\xd8thumb",
    }
    item.update(overrides)
    return item


def test_auto_success_does_not_store_by_default():
    """成功收尾默认不入库(remote_auto_store_enable 默认 False,历史行为切换)。

    原图/缩略图零写入 game_screenshot;译文上屏、标题、在途标记清除、
    回执送达均不回归;record_id 为 None(签名缓存条目溯源列留空)。
    """
    store = _StubStore()
    host = _AutoHost(store)
    host._handle_remote_auto_done(_done_item())
    assert store.inserts == []  # game_screenshot 零写入(原图/缩略图不入库)
    assert host.displayed == ["自动化译文\n"]  # 译文上屏不回归
    assert host.titles == ["翻译完成"]
    assert host._lanes.busy(DOMAIN_REMOTE_AUTO) is False  # 域槽释放
    assert host._remote_automation.results == [(_AUTO_SIG, "自动化译文")]  # 回执送达
    assert host._remote_automation.screenshot_ids == [None]  # 无记录 id 可溯源


def test_auto_success_stores_when_enabled():
    """开关放行(remote_auto_store_enable=True)恢复入库:字段规则与手动一致。

    保留历史行为的验证价值:放行仅改开关取值,入库路径本身未删除。
    """
    store = _StubStore()
    host = _AutoHost(store)
    host._config.remote_auto_store_enable = True
    host._handle_remote_auto_done(_done_item())
    assert len(store.inserts) == 1
    record = store.inserts[0]
    assert record["ocr_text"] == "自动化译文"  # 视觉链路只返回译文:与手动一致存译文
    assert record["img_original"] == b"\xff\xd8original"
    assert record["img_thumbnail"] == b"\xff\xd8thumb"
    assert 1_000_000_000_000 <= record["ts"] < 10_000_000_000_000  # 13 位毫秒
    assert host.displayed == ["自动化译文\n"]
    assert host.titles == ["翻译完成"]
    assert host._lanes.busy(DOMAIN_REMOTE_AUTO) is False
    assert host._remote_automation.screenshot_ids == [1]  # record_id 溯源恢复


def test_auto_store_enabled_failure_still_writes_nothing():
    """开关开启也不改变失败/中止语义:入库仅发生在成功收尾,依旧零写入。"""
    store = _StubStore()
    host = _AutoHost(store)
    host._config.remote_auto_store_enable = True
    host._handle_remote_auto_done(_done_item(text="", error="空译文"))
    host._handle_remote_auto_done(_done_item(aborted=True, text=None))
    assert store.inserts == []


def test_manual_screenshot_done_stores_images():
    """三条手动路径(单击/快捷键/遥控单击)共用的收尾仍写原图/缩略图。

    三者全部汇聚 request_screenshot_translation → _screenshot_worker →
    _handle_screenshot_done;remote_auto_store_enable 只作用于自动化专用的
    _store_remote_auto_record,手动入口不读该开关(回归红线)。
    """
    store = _StubStore()
    displayed: list[str] = []
    titles: list[str] = []
    host = SimpleNamespace(
        _translation_seq=1,
        _translating=True,
        _screenshot_store=store,
        _display_text=displayed.append,
        _update_title=titles.append,
    )
    ScreenshotFlowMixin._handle_screenshot_done(
        host,
        {
            "seq": 1,
            "text": "手动译文",
            "original_jpeg": b"\xff\xd8original",
            "thumb_jpeg": b"\xff\xd8thumb",
        },
    )
    assert len(store.inserts) == 1
    record = store.inserts[0]
    assert record["img_original"] == b"\xff\xd8original"
    assert record["img_thumbnail"] == b"\xff\xd8thumb"
    assert record["ocr_text"] == "手动译文"
    assert displayed == ["手动译文\n"]
    assert titles == ["翻译完成"]


def test_auto_failure_and_abort_write_nothing():
    """失败（空文本）与中止路径：零写入、不上屏；中止回执不带译文。"""
    store = _StubStore()
    host = _AutoHost(store)
    host._handle_remote_auto_done(_done_item(text="", error="空译文"))
    assert store.inserts == []
    assert host.displayed == []
    assert host.titles == ["翻译失败"]
    host_aborted = _AutoHost(store)
    host_aborted._handle_remote_auto_done(_done_item(aborted=True, text=None))
    assert store.inserts == []
    assert host_aborted.displayed == []
    assert host_aborted._remote_automation.results == [(_AUTO_SIG, None)]


def test_auto_stale_generation_writes_nothing():
    """轮次 generation 过期：零写入、不上屏、不回传控制器（旧轮不回污染新轮）。"""
    store = _StubStore()
    host = _AutoHost(store)
    host._remote_automation.generation = 2
    host._handle_remote_auto_done(_done_item(generation=1))
    assert store.inserts == []
    assert host.displayed == []
    assert host._remote_automation.results == []  # 旧轮不回传


def test_auto_success_receipt_releases_domain_slot_and_next_change_resubmits():
    """回归：首轮成功回执必须释放自动化域槽，下一次画面变化能提交第二轮。"""
    host = _AutoHost(_StubStore())
    frames = {"image": _gradient_image()}
    submitted: list[tuple[object, LaneTicket]] = []
    timer = _StubTimer()

    def _make_timer(interval_ms: int, on_tick) -> _StubTimer:
        timer.on_tick = on_tick
        return timer

    def _submit(window, image, signature) -> bool:
        # 与真实宿主同语义：域容量满则拒绝；受理则占用一个域 ticket
        if host._is_remote_auto_busy():
            return False
        started = host._start_lane(DOMAIN_REMOTE_AUTO)
        if started is None:
            return False
        ticket, _stop = started
        submitted.append((signature, ticket))
        return True

    controller = RemoteAutomationController(
        interval=0.5,
        cache_size=3,
        has_windows=lambda: True,
        is_busy=host._is_remote_auto_busy,
        display=host._display_remote_auto_text,
        submit=_submit,
        notify=host._update_title,
        suppress_frame=lambda window, suppressed: None,
        get_windows_hidden=lambda: False,
        set_windows_hidden=lambda value: None,
        bbox_provider=lambda window: (0, 0, 100, 100),
        capture_fn=lambda bbox: frames["image"],
        timer_factory=_make_timer,
    )
    host._remote_automation = controller  # 回执经宿主收尾链回到控制器

    controller.toggle_automation()
    controller.on_trigger_clicked(_StubWindow("w"))
    assert len(submitted) == 1
    assert host._lanes.busy(DOMAIN_REMOTE_AUTO) is True  # 首轮受理后域槽被占用

    signature, ticket = submitted[0]
    host._handle_remote_auto_done(
        _done_item(
            seq=ticket.seq,
            signature=signature,
            ticket=ticket,
            generation=controller.generation,
        )
    )
    assert host._lanes.busy(DOMAIN_REMOTE_AUTO) is False  # 域槽释放
    assert host._is_remote_auto_busy() is False
    assert host.displayed == ["自动化译文\n"]
    assert controller._in_flight is False  # 控制器在途标记同步清除

    frames["image"] = _gradient_image(offset=40)  # 游戏流程继续：画面变化
    timer.on_tick()
    assert len(submitted) == 2  # 能继续提交第二轮（而非 change_hold）
    assert submitted[1][0] == exact_signature(frames["image"])


def test_auto_failure_and_abort_receipts_release_domain_slot():
    """失败（空文本）与中止（text=None）回执同样释放自动化域槽。"""
    for overrides in ({"text": "", "error": "空译文"}, {"aborted": True, "text": None}):
        host = _AutoHost(_StubStore())
        started = host._start_lane(DOMAIN_REMOTE_AUTO)
        assert started is not None
        ticket = started[0]
        host._handle_remote_auto_done(_done_item(ticket=ticket, **overrides))
        assert host._lanes.busy(DOMAIN_REMOTE_AUTO) is False
        assert host._is_remote_auto_busy() is False
        assert host._remote_automation.results == [(_AUTO_SIG, None)]


def test_auto_multi_region_receipt_releases_domain_slot():
    """多瞄准器分流：区域回执同样释放域槽（单/多共用同一判定）。"""
    host = _AutoHost(_StubStore())
    started = host._start_lane(DOMAIN_REMOTE_AUTO)
    assert started is not None
    ticket = started[0]
    host._handle_remote_auto_done(_done_item(ticket=ticket, region_index=1))
    assert host._lanes.busy(DOMAIN_REMOTE_AUTO) is False
    assert host._remote_automation.region_indices == [1]  # 区域路由信息保留
    assert host.displayed == []  # 显示由控制器 wave 编排


def test_auto_submit_rejected_when_capture_lock_writes_nothing():
    """抓屏时序进行中：提交不受理（不起 worker），store 零写入。"""
    store = _StubStore()
    host = _AutoHost(store)
    host._capture_in_progress = True  # 手动截图隐藏周期进行中
    accepted = host._submit_remote_auto_translation(_StubWindow("w"), _gradient_image(), _AUTO_SIG)
    assert accepted is False
    assert store.inserts == []


def test_auto_cache_hit_writes_nothing(monkeypatch):
    """缓存命中：直接上屏、不经 worker（API 桩一旦被调用即失败）→ store 零写入。"""

    def _forbidden(*args: object, **kwargs: object) -> str:
        raise AssertionError("缓存命中不应发起 API")

    monkeypatch.setattr(flow_module, "translate_image_verified", _forbidden)
    store = _StubStore()
    host = _AutoHost(store)
    controller = RemoteAutomationController(
        interval=0.5,
        cache_size=3,
        has_windows=lambda: True,
        is_busy=lambda: False,
        display=host._display_remote_auto_text,
        submit=host._submit_remote_auto_translation,
        notify=lambda text: None,
        suppress_frame=lambda window, suppressed: None,
        get_windows_hidden=lambda: False,
        set_windows_hidden=lambda value: None,
        bbox_provider=lambda window: (0, 0, 100, 100),
        capture_fn=lambda bbox: _gradient_image(),
        timer_factory=lambda interval_ms, on_tick: _StubTimer(),
    )
    controller.toggle_automation()
    controller.on_translation_result(exact_signature(_gradient_image()), "预存译文")
    controller.on_trigger_clicked(_StubWindow("w"))
    assert host.displayed == ["预存译文\n"]
    assert store.inserts == []


# ---- 持久化缓存接线（内存优先 → 数据库 → API；feat/remote-cache-persist） ----------


def _make_controller(
    displayed,
    submitted,
    *,
    persistent_lookup=None,
    persistent_put=None,
    submit_ok=True,
    settle_frames=1,
    capture_fn=None,
    settle_callback=None,
    scheme=None,
):
    """接线测试共用控制器：图像/签名确定，提交与持久化回调可观测。

    返回 ``(controller, timer)``：timer 为手动驱动的 _StubTimer（tick 用）。
    """
    timer = _StubTimer()

    def _make_timer(interval_ms: int, on_tick) -> _StubTimer:
        timer.interval_ms = interval_ms
        timer.on_tick = on_tick
        return timer

    controller = RemoteAutomationController(
        interval=0.5,
        cache_size=3,
        has_windows=lambda: True,
        is_busy=lambda: False,
        display=displayed.append,
        submit=lambda window, image, hash_value: (
            (submitted.append(hash_value) or True) if submit_ok else False
        ),
        notify=lambda text: None,
        suppress_frame=lambda window, suppressed: None,
        get_windows_hidden=lambda: False,
        set_windows_hidden=lambda value: None,
        bbox_provider=lambda window: (0, 0, 100, 100),
        capture_fn=capture_fn or (lambda bbox: _gradient_image()),
        timer_factory=_make_timer,
        persistent_lookup=persistent_lookup,
        persistent_put=persistent_put,
        settle_frames=settle_frames,
        settle_callback=settle_callback,
        scheme=scheme,
    )
    return controller, timer


def test_constructor_rejects_non_callable_persistent_callbacks():
    """持久化回调注入契约：非 callable 非 None 时构造期报错（None 合法=不接线）。"""
    base = dict(
        interval=0.5,
        cache_size=3,
        has_windows=lambda: True,
        is_busy=lambda: False,
        display=lambda text: None,
        submit=lambda window, image, hash_value: True,
        notify=lambda text: None,
        suppress_frame=lambda window, suppressed: None,
        get_windows_hidden=lambda: False,
        set_windows_hidden=lambda value: None,
    )
    with pytest.raises(TypeError, match="persistent_lookup"):
        RemoteAutomationController(**base, persistent_lookup="bad")
    with pytest.raises(TypeError, match="persistent_put"):
        RemoteAutomationController(**base, persistent_put=123)
    # None 合法：不接线，构造成功且行为与纯内存时代一致
    RemoteAutomationController(**base)


def test_persistent_hit_displays_without_api_and_restart_forces_api(monkeypatch):
    """首轮持久化命中：直接上屏不发 API、不入历史、回填内存；

    重启轮（auto 态再次单击 A）：跳过两级缓存强制发起 API（缓存错误命中
    的人工兜底），持久层不被再次查询，也不产生缓存命中上屏。
    """

    displayed, submitted, lookups = [], [], []
    sig = exact_signature(_gradient_image())
    controller, _ = _make_controller(
        displayed,
        submitted,
        persistent_lookup=lambda signature: (lookups.append(signature), "库译文")[1],
    )
    controller.toggle_automation()
    controller.on_trigger_clicked(_StubWindow("w"))
    assert displayed == ["库译文"]  # 首轮命中直接上屏
    assert submitted == []  # 未发 API
    assert lookups == [sig]  # 持久层查询恰一次
    assert controller._cache.lookup(sig) == "库译文"  # 回填内存（白盒验证）
    controller.on_trigger_clicked(_StubWindow("w"))  # 重启轮：人工兜底
    assert submitted == [sig]  # 跳过缓存强制发起 API
    assert lookups == [sig]  # 持久层未被再次查询
    assert displayed == ["库译文"]  # 无命中上屏（等待 API 回执）
    controller.on_translation_result(sig, "API 新译文", screenshot_id=None)
    assert displayed == ["库译文"]  # 回执上屏由宿主收尾链负责，控制器不直显


def test_persistent_miss_submits_then_put_with_region_and_screenshot_id():
    """未命中：正常提交 API；成功回执触发恰一次持久化写入（含 region 与溯源 id）。"""
    displayed, submitted, puts, lookups = [], [], [], []
    sig = exact_signature(_gradient_image())
    controller, _ = _make_controller(
        displayed,
        submitted,
        persistent_lookup=lambda signature: lookups.append(signature) or None,
        persistent_put=lambda signature, text, w, h, sid: puts.append((signature, text, w, h, sid)),
    )
    controller.toggle_automation()
    controller.on_trigger_clicked(_StubWindow("w"))
    assert submitted == [sig]  # 未命中 → 提交
    assert lookups == [sig]
    assert displayed == []
    controller.on_translation_result(sig, "API译文", screenshot_id=42)
    assert puts == [(sig, "API译文", 64, 48, 42)]  # region 来自抓屏 image.size
    assert displayed == []  # 写缓存不等于上屏（上屏由宿主收尾链负责）


def test_persistent_put_skipped_on_abort_or_missing_text():
    """中止/失败回执（text=None）：不触发持久化写入，pending_region 清空。"""
    submitted, puts = [], []
    sig = exact_signature(_gradient_image())
    controller, _ = _make_controller(
        [],
        submitted,
        persistent_put=lambda signature, text, w, h, sid: puts.append((signature, text, w, h, sid)),
    )
    controller.toggle_automation()
    controller.on_trigger_clicked(_StubWindow("w"))
    assert controller._pending_region == (64, 48)  # 受理成功已记录
    controller.on_translation_result(sig, None)  # 中止：无译文
    assert puts == []
    assert controller._pending_region is None


def test_pending_region_not_left_on_rejected_submit():
    """提交被拒：不残留区域尺寸；后续防御性回执 region 兜底 None。"""
    submitted, puts = [], []
    sig = exact_signature(_gradient_image())
    controller, _ = _make_controller(
        [],
        submitted,
        persistent_put=lambda signature, text, w, h, sid: puts.append((signature, text, w, h, sid)),
        submit_ok=False,
    )
    controller.toggle_automation()
    controller.on_trigger_clicked(_StubWindow("w"))
    assert submitted == []
    assert controller._pending_region is None  # 被拒即清空
    controller.on_translation_result(sig, "迟到的译文", 5)
    assert puts == [(sig, "迟到的译文", None, None, 5)]


def test_auto_store_degraded_keeps_display():
    """store 降级（insert 返回 None）：仅上屏不入库，回执照常送达。"""
    store = _StubStore(fail=True)
    host = _AutoHost(store)
    host._handle_remote_auto_done(_done_item())
    assert store.inserts == []
    assert host.displayed == ["自动化译文\n"]
    assert host.titles == ["翻译完成"]
    assert host._remote_automation.results == [(_AUTO_SIG, "自动化译文")]


def test_auto_store_error_keeps_display_and_receipt():
    """store 抛错：上屏与在途回执不受影响（异常不得打断收尾链）。"""
    store = _StubStore(explode=True)
    host = _AutoHost(store)
    host._handle_remote_auto_done(_done_item())
    assert host.displayed == ["自动化译文\n"]
    assert host.titles == ["翻译完成"]
    assert host._remote_automation.results == [(_AUTO_SIG, "自动化译文")]


def test_auto_store_missing_keeps_display():
    """store 不可用（None）：仅上屏不入库。"""
    host = _AutoHost(None)
    host._handle_remote_auto_done(_done_item())
    assert host.displayed == ["自动化译文\n"]
    assert host.titles == ["翻译完成"]


# ---- 宿主持久化回调（开关短路 / 真实读写 / 回执透传 / 手动链路红线） ----------------


def test_host_persistent_callbacks_short_circuit_and_passthrough(tmp_path):
    """开关关闭恒未命中且零写入；开启后真实读写（每次读 config，热重载生效）。"""
    from renpy_overlay.screenshot.store import open_store as open_real_store

    store = open_real_store(str(tmp_path))
    host = _AutoHost(store)
    host._config = SimpleNamespace(
        remote_cache_persist_enable=False, remote_cache_db_size_count=40000
    )
    sig = exact_signature(_gradient_image())
    assert host._lookup_persistent_cache(sig) is None  # 关闭：恒未命中
    host._put_persistent_cache(sig, "译文", 10, 20, None)  # 关闭：跳过写入
    assert store.signature_cache_count() == 0
    host._config.remote_cache_persist_enable = True  # 热重载：下次调用即生效
    assert host._lookup_persistent_cache(sig) is None  # 空库未命中
    host._put_persistent_cache(sig, "译文", 10, 20, None)
    assert store.signature_cache_count() == 1
    assert host._lookup_persistent_cache(sig) == "译文"
    store.close()


def test_host_persistent_lookup_tolerates_incompatible_store():
    """store 缺少缓存接口（如旧替身）：异常吞噬按未命中处理，不波及主线程。"""
    host = _AutoHost(_StubStore())
    host._config = SimpleNamespace(
        remote_cache_persist_enable=True, remote_cache_db_size_count=40000
    )
    assert host._lookup_persistent_cache(exact_signature(_gradient_image())) is None
    host._put_persistent_cache(exact_signature(_gradient_image()), "译文", 1, 1, None)


def test_auto_done_passes_record_id_to_controller(tmp_path):
    """成功收尾链:落库 record_id 随回执透传控制器(持久化缓存溯源用)。"""
    from renpy_overlay.screenshot.store import open_store as open_real_store

    store = open_real_store(str(tmp_path))
    host = _AutoHost(store)
    host._config = SimpleNamespace(
        remote_cache_persist_enable=True,
        remote_cache_db_size_count=40000,
        remote_auto_store_enable=True,  # 入库放行:才有 record_id 可透传
    )
    host._handle_remote_auto_done(_done_item())
    assert host._remote_automation.screenshot_ids == [1]  # 首条插入记录 id
    store.close()


def test_manual_screenshot_path_never_touches_persistent_cache():
    """范围红线：手动截图翻译链路源码不得引用持久化缓存（防将来误接线）。

    手动单击与快捷键截图翻译的既有约定：不查缓存、始终调 API、成功不写
    任何缓存——本断言从源码层锁定该边界（快捷键链路复用同一入口）。
    """
    import inspect

    from renpy_overlay.stream.screenshot_flow import ScreenshotFlowMixin

    for name in (
        "request_screenshot_translation",
        "_capture_restore_then",
        "_screenshot_worker",
        "_handle_screenshot_done",
    ):
        source = inspect.getsource(getattr(ScreenshotFlowMixin, name))
        assert "persistent" not in source, f"{name} 不得触碰持久化缓存"


# ---- 稳定窗口（settle_frames>1；打字机中间态过滤） ----------------------------------


def test_settle_window_delays_submit_until_stable():
    """settle_frames=3：首轮进入观察不提交；连续相似 tick 达 3 帧后提交。"""
    sig = exact_signature(_gradient_image())
    displayed, submitted = [], []
    controller, timer = _make_controller(displayed, submitted, settle_frames=3)
    controller.toggle_automation()
    controller.on_trigger_clicked(_StubWindow("w"))  # 首轮进入观察（进入帧=第 1 帧）
    assert submitted == []  # 观察期不提交
    assert controller._settle_pending is True
    assert controller._settle_count == 1
    timer.on_tick()  # 第 2 帧相似
    assert controller._settle_count == 2
    assert submitted == []
    timer.on_tick()  # 第 3 帧相似 → 达标提交
    assert submitted == [sig]
    assert controller._settle_pending is False  # 观察态已清


def test_settle_window_refreshes_candidate_on_typewriter():
    """打字机持续输出：每帧与候选不相似 → 候选刷新归 1，中间态永不提交。"""
    frames = [
        _gradient_image(offset=0),
        _gradient_image(offset=40),
        _gradient_image(offset=80),
        _gradient_image(offset=120),
        _gradient_image(offset=160),
    ]
    iterator = iter(frames * 3)
    displayed, submitted = [], []
    controller, timer = _make_controller(
        displayed,
        submitted,
        settle_frames=3,
        capture_fn=lambda bbox: next(iterator),
    )
    controller.toggle_automation()
    controller.on_trigger_clicked(_StubWindow("w"))  # 帧 A 进入观察
    for _ in range(5):
        timer.on_tick()  # 每帧都与候选不相似 → 持续刷新候选
    assert submitted == []  # 中间态零提交
    assert controller._settle_pending is True  # 仍在观察（候选持续刷新）


def test_settle_frames_one_keeps_legacy_immediate_submit():
    """settle_frames=1：无稳定窗口，判变通过直接提交（现状行为回归）。"""
    displayed, submitted = [], []
    controller, timer = _make_controller(displayed, submitted, settle_frames=1)
    controller.toggle_automation()
    controller.on_trigger_clicked(_StubWindow("w"))  # 首轮直接提交
    assert submitted == [exact_signature(_gradient_image())]
    assert controller._settle_pending is False
    timer.on_tick()  # 无变化：不重复提交
    assert submitted == [exact_signature(_gradient_image())]


def test_settle_observation_frozen_while_busy():
    """busy 冻结：观察计数不推进、不丢失；恢复后继续计数直到达标。"""
    sig = exact_signature(_gradient_image())
    displayed, submitted = [], []
    controller, timer = _make_controller(displayed, submitted, settle_frames=3)
    controller.toggle_automation()
    controller.on_trigger_clicked(_StubWindow("w"))
    controller._is_busy = lambda: True  # 白盒置忙碌（观察态冻结）
    timer.on_tick()
    assert controller._settle_count == 1  # 冻结不推进
    assert controller._settle_pending is True  # 不丢失
    controller._is_busy = lambda: False
    timer.on_tick()  # 恢复后继续
    timer.on_tick()  # 达标提交
    assert submitted == [sig]


def test_restart_round_during_settle_forces_submit_and_clears():
    """观察中再次点击 A：跳过观察与缓存强制提交，观察态清空（人工兜底）。"""
    sig = exact_signature(_gradient_image())
    displayed, submitted = [], []
    controller, _ = _make_controller(displayed, submitted, settle_frames=3)
    controller.toggle_automation()
    controller.on_trigger_clicked(_StubWindow("w"))
    assert controller._settle_pending is True
    controller.on_trigger_clicked(_StubWindow("w"))  # 重启轮强制
    assert submitted == [sig]
    assert controller._settle_pending is False
    assert controller._settle_candidate is None


def test_stop_cycle_clears_settle_state():
    """停止周期（菜单关/快捷键退出/B 离开）：稳定观察态一并清空。"""
    displayed, submitted = [], []
    controller, _ = _make_controller(displayed, submitted, settle_frames=3)
    controller.toggle_automation()
    controller.on_trigger_clicked(_StubWindow("w"))
    assert controller._settle_pending is True
    controller.toggle_automation()  # 菜单关 → set_enabled(False) → _stop_cycle
    assert controller._settle_pending is False
    assert controller._settle_candidate is None
    assert controller._settle_count == 0


def test_stop_cycle_clears_stale_in_flight_marker():
    """停止周期即放弃在途跟踪（快捷键退出再进入等跨会话不残留标记）。"""
    h = _Harness()
    h.controller.toggle_automation()
    h.controller.on_trigger_clicked(_StubWindow("w"))
    assert h.controller._in_flight is True  # 首轮在途（尚未回执）
    h.controller.on_hotkey_mode_changed(False)  # 快捷键退出 → _stop_cycle
    assert h.controller._in_flight is False
    assert h.controller._pending_region is None


def test_settle_callback_notified_on_enter_and_exit():
    """停顿回调链：进入观察通知 True；稳定达标提交/重启轮/停止周期通知 False。"""
    sig = exact_signature(_gradient_image())
    displayed, submitted = [], []
    settle_events: list[bool] = []
    controller, timer = _make_controller(
        displayed,
        submitted,
        settle_frames=3,
        settle_callback=settle_events.append,
    )
    controller.toggle_automation()
    controller.on_trigger_clicked(_StubWindow("w"))  # 进入观察
    assert settle_events == [True]
    timer.on_tick()
    timer.on_tick()  # 达标提交 → _clear_settle
    assert submitted == [sig]
    assert settle_events == [True, False]
    controller.on_trigger_clicked(_StubWindow("w"))  # 重启轮强制：不进观察无新通知
    assert submitted == [sig, sig]
    assert settle_events == [True, False]
    controller.toggle_automation()  # 停止周期（未在观察中）：静默不重复通知
    assert settle_events == [True, False]


def test_settle_callback_false_on_stop_cycle_while_observing():
    """观察中停止周期（快捷键退出等）：通知 False 停图标（随后窗口销毁）。"""
    settle_events: list[bool] = []
    controller, timer = _make_controller(
        [], [], settle_frames=3, settle_callback=settle_events.append
    )
    controller.toggle_automation()
    controller.on_trigger_clicked(_StubWindow("w"))
    assert settle_events == [True]
    controller.on_hotkey_mode_changed(False)  # 快捷键退出 → _stop_cycle → 清观察
    assert settle_events == [True, False]


def test_settle_callback_rejected_when_not_callable():
    """停顿回调注入契约:非 callable 非 None 时构造期报错(None 合法=不接线)。"""
    base = dict(
        interval=0.5,
        cache_size=3,
        has_windows=lambda: True,
        is_busy=lambda: False,
        display=lambda text: None,
        submit=lambda window, image, hash_value: True,
        notify=lambda text: None,
        suppress_frame=lambda window, suppressed: None,
        get_windows_hidden=lambda: False,
        set_windows_hidden=lambda value: None,
    )
    with pytest.raises(TypeError, match="settle_callback"):
        RemoteAutomationController(**base, settle_callback="bad")
    RemoteAutomationController(**base)  # None 合法:不接线


# ---- 感知方案控制器行为(算法 2;与精确方案对照) ----------------------------------


def test_perceptual_scheme_settle_tolerates_noise_frames():
    """感知方案:噪点变体帧与候选相似 → settle 达标提交。

    对照:同帧序列在精确方案下永不达标(噪点帧哈希必不同,候选持续刷新)。
    """
    base = _subtitle_frame("Fata Morgana.")
    frames = iter([base, _noisy_variant(base), _noisy_variant(base, seed=11)])
    displayed, submitted = [], []
    controller, timer = _make_controller(
        displayed,
        submitted,
        settle_frames=3,
        capture_fn=lambda bbox: next(frames),
        scheme=PERCEPTUAL_GRID_SCHEME,
    )
    controller.toggle_automation()
    controller.on_trigger_clicked(_StubWindow("w"))  # 进入帧 = 候选帧 1
    timer.on_tick()  # 噪点帧 2:与候选相似,计数推进
    timer.on_tick()  # 噪点帧 3:达标提交
    assert len(submitted) == 1


def test_perceptual_scheme_cache_hits_on_noisy_variant():
    """感知方案内存缓存:格子微差(≤阈值)命中、全超阈不命中。"""
    cache = RemoteAutoCache(3, PERCEPTUAL_GRID_SCHEME)
    sig = grid_signature(_subtitle_frame("Fata Morgana."))
    cache.put(sig, "A")
    assert cache.lookup(tuple(v + 2 for v in sig)) == "A"  # 全格 ±2 无超阈
    assert cache.lookup(tuple(v + 30 for v in sig)) is None  # 全格超阈


def test_remote_cache_default_scheme_is_exact():
    """缺省 scheme = 精确哈希(实验分支既有行为/测试零改动)。"""
    cache = RemoteAutoCache(3)
    cache.put("a" * 64, "x")
    assert cache.lookup("a" * 64) == "x"
    assert cache.lookup("b" * 64) is None


def test_no_change_tick_logs_debug_not_info(monkeypatch):
    """无变化 tick 降回 DEBUG(实验合并后长期运行口径):静止画面不刷 INFO。

    实验期曾升级 INFO 每帧留痕统计判变频率;合并后回归原感知签名的
    DEBUG 静默口径,事件型行(change=y/decide/api/result)仍为 INFO。
    """
    h = _Harness()
    h.controller.toggle_automation()
    h.controller.on_trigger_clicked(_StubWindow("w"))
    h.finish_flight()  # 清在途:下一 tick 与基准同图 → 走无变化分支
    calls: list[str] = []
    monkeypatch.setattr(
        "renpy_overlay.screenshot.remote_automation.logger",
        SimpleNamespace(
            debug=lambda msg, *args: calls.append(f"DEBUG:{msg}"),
            info=lambda msg, *args: calls.append(f"INFO:{msg}"),
            warning=lambda msg, *args: calls.append(f"WARNING:{msg}"),
        ),
    )
    h.tick()
    assert any("change=n" in c for c in calls if c.startswith("DEBUG:"))
    assert not any(c.startswith("INFO:") for c in calls)


def test_auto_worker_success_encodes_original_and_thumbnail(monkeypatch):
    """worker 成功：随结果回传原图与缩略图 JPEG 编码（复用 processing 纯函数）。"""
    monkeypatch.setattr(
        flow_module, "translate_image_verified", lambda *args, **kwargs: "worker 译文"
    )
    host = _AutoHost(_StubStore())
    host._remote_auto_worker(
        LaneTicket(DOMAIN_REMOTE_AUTO, 1),
        0,
        0,
        1,
        _gradient_image(size=(200, 100)),
        _AUTO_SIG,
        threading.Event(),
        {},
    )
    item = host.worker_result()
    assert item["text"] == "worker 译文"
    assert item["aborted"] is False
    assert item["original_jpeg"][:2] == b"\xff\xd8"  # JPEG 魔数
    assert item["thumb_jpeg"][:2] == b"\xff\xd8"


def test_auto_worker_aborted_skips_encoding(monkeypatch):
    """worker 中止：携带 aborted 回执、不生成入库图像。"""

    def _forbidden(*args: object, **kwargs: object) -> str:
        raise AssertionError("已中止不应发起 API")

    monkeypatch.setattr(flow_module, "translate_image_verified", _forbidden)
    host = _AutoHost(_StubStore())
    stop = threading.Event()
    stop.set()
    host._remote_auto_worker(
        LaneTicket(DOMAIN_REMOTE_AUTO, 1),
        0,
        0,
        1,
        _gradient_image(),
        _AUTO_SIG,
        stop,
        {},
    )
    item = host.worker_result()
    assert item["aborted"] is True
    assert item["text"] is None
    assert item["original_jpeg"] is None
    assert item["thumb_jpeg"] is None


def test_auto_worker_failure_reports_error_without_images(monkeypatch):
    """worker 失败：收敛为 error 回执、不生成入库图像。"""

    def _fail(*args: object, **kwargs: object) -> str:
        raise RuntimeError("网络错误")

    monkeypatch.setattr(flow_module, "translate_image_verified", _fail)
    host = _AutoHost(_StubStore())
    host._remote_auto_worker(
        LaneTicket(DOMAIN_REMOTE_AUTO, 1),
        0,
        0,
        1,
        _gradient_image(),
        _AUTO_SIG,
        threading.Event(),
        {},
    )
    item = host.worker_result()
    assert item["aborted"] is False
    assert item["error"] == "网络错误"
    assert item["text"] is None
    assert item["original_jpeg"] is None
    assert item["thumb_jpeg"] is None


# ---- 截图前隐藏瞄准器 B（修订 A4 决议：拖动 B 污染感知签名与缓存命中） ------


def test_hide_arm_called_before_first_round_capture():
    """需求三.1：首轮截图开始前隐藏瞄准器 B（回调先于抓屏执行）。"""
    harness = _Harness()
    order: list[str] = []
    original_capture = harness._capture

    def _capture_recording(bbox):
        order.append("capture")
        return original_capture(bbox)

    harness.controller._capture_fn = _capture_recording
    original_hide = harness._record_arm_hide

    def _hide_recording():
        order.append("hide_arm")
        original_hide()

    harness.controller._hide_arm = _hide_recording
    window = _StubWindow("red")
    harness.controller.set_enabled(True)
    harness.controller.on_trigger_clicked(window)
    assert order == ["hide_arm", "capture"]  # 抓屏前先隐藏 B
    assert harness.arm_hides == 1


def test_hide_arm_called_every_cycle_tick():
    """需求三.1：周期截图每轮开始前都隐藏 B（连续两轮各一次，累计计数）。"""
    harness = _Harness()
    window = _StubWindow("red")
    harness.controller.set_enabled(True)
    harness.controller.on_trigger_clicked(window)  # 首轮
    harness.tick()  # 周期第一轮（画面同基准：无变化路径）
    harness.tick()  # 周期第二轮
    assert harness.arm_hides == 3  # 首轮 + 两个周期 tick 各一次


def test_hide_arm_defaults_to_none_safely():
    """缺省不注入回调：抓屏路径不受影响（既有宿主/测试形态不回归）。"""
    harness = _Harness()
    harness.controller._hide_arm = None
    window = _StubWindow("red")
    harness.controller.set_enabled(True)
    harness.controller.on_trigger_clicked(window)
    assert harness.submitted  # 首轮抓屏与提交照常
