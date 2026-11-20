"""一键字幕：整段视频直接生成双语 ASS 字幕（时间戳 ASR + 分行编排 + 批量翻译）。

需求（future/一键字幕）：对当前视频一次性完成 语音识别 → 按时间戳编排
字幕行 → 调用现有翻译模型 → 字幕文件生成，无需人工预先切片。与手动
「制作字幕」（逐切片 ASR，editor_window._SubtitleWorker）并存互不影响；
删除本模块 + editor_window 按钮接线即可整体移除特性。

流程与线程模型（与 _SubtitleWorker 同模式）：

    extract_wav 整段音轨(16k 单声道 PCM16)
      -> DashScope Recognition 流式喂入（asr_rt 三键，fun-asr realtime 系；
         句子结束事件自带 begin_time/end_time 毫秒时间戳）
      -> 分组批量翻译（约 10 句/次「编号|译文」协议 +「/」分行标记；
         协议失败自动回退逐句 translate_text）
      -> 中文字幕编排（每行 ≤16 字、词语边界保护、显示 1–5 秒、
         连续文本阅读速度约 5–7 字/秒）
      -> 双语 ASS 逐批追加落盘（头段一次 + Dialogue 逐条 flush，
         中断保留已写内容）

字幕规则（需求确认）：
- 每行中文字幕最多 16 字（按非空白字符数计，含标点）；
- 不得在词语中间截断：断行优先句末标点 → 句中标点 → 空格/ASCII 词
  边界 → CJK 硬切兜底（无词典场景记 warning；ASCII 词内不落刀，
  不可分割的超长英文单词允许超宽，词完整性优先于行宽）；
- 行显示至下一行起点、至多 5 秒（无后续行时放宽到 5 秒；间隙充足时
  自动满足 ≥1 秒下限；紧邻后续行时防重叠优先，可能短于 1 秒）；
- 连续文本行时长随语音节奏（句 span 按行字数加权分摊），正常语速下
  阅读速度落在约 5–7 字/秒带内；
- 双语行：原文按中文行字数加权切块对应（同句拆多行时为长度加权近似
  对齐）；生成的字幕经「加载字幕」按时间轴映射为切片。

剪辑域槽：worker 开始经 ``api_acquire`` 占用宿主剪辑域局部槽（与制作
字幕同模式，不阻塞前台其他 API），结束/失败/中断在 ``finally`` 释放。

配置：复用实时 ASR 三键（``api_base_url_asr_rt`` / ``model_asr_rt`` /
``api_key_asr_rt``，不回退其它链路，任一为空由调用方降级提示）+ 翻译
主链三键；dashscope 延迟导入（依赖缺失不影响主程序启动，与 asr_rt 同
策略）。
"""

from __future__ import annotations

import io
import json
import logging
import re
import threading
import time
import wave
from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import QThread, pyqtSignal

from ..prompts import SUBTITLE_ZH_SYSTEM_PROMPT
from ..translator import TranslationError, translate_text
from .asr_rt import openai_base_url_to_ws_url, resolve_asr_rt_options
from .av_media import extract_wav
from .clip.editing.subtitle import (
    ASS_HEADER,
    SubtitleEntry,
    build_ass_dialogue,
    parse_ass,
)

logger = logging.getLogger("renpy_overlay.video.one_click_subtitle")

__all__ = [
    "ASR_SAMPLE_RATE",
    "ASR_STAGE_INTERVAL_S",
    "AsrSentence",
    "CHUNK_MS",
    "CacheState",
    "CacheWriter",
    "DashscopeSentenceClient",
    "FEED_REALTIME_FACTOR",
    "FINISH_WAIT_INTERVAL_S",
    "MAX_DISPLAY_MS",
    "MAX_LINE_CHARS",
    "MIN_DISPLAY_MS",
    "OneClickSubtitleError",
    "OneClickSubtitleWorker",
    "RESUME_OVERLAP_S",
    "SUBTITLE_ZH_SYSTEM_PROMPT",
    "SentencePlan",
    "TRANSLATE_BATCH_SIZE",
    "build_sentence_plans",
    "cache_path_for",
    "collect_sentences",
    "count_chars",
    "format_mmss",
    "iter_translate_batches",
    "load_cache_sentences",
    "match_cache_meta",
    "parse_batch_reply",
    "plan_subtitle_entries",
    "read_cache_state",
    "read_resume_point",
    "run_one_click",
    "split_src_aligned",
    "split_zh_lines",
    "translate_batch",
]

#: 每行中文字幕最多字数（需求；按非空白字符数计，含标点）
MAX_LINE_CHARS = 16
#: 行显示时长上限（需求：不超过 5 秒）
MAX_DISPLAY_MS = 5_000
#: 行显示时长下限（需求：不低于 1 秒；由「显示至下一行起点」规则在
#: 间隙充足时自动满足，紧邻后续行时防重叠优先、允许短于下限）
MIN_DISPLAY_MS = 1_000
#: 批量翻译每组句数（请求数与中断粒度的折中；用户已确认批量方案）
TRANSLATE_BATCH_SIZE = 10
#: ASR 喂入分片时长（毫秒）：喂入节奏与中断检查粒度
CHUNK_MS = 200
#: 识别采样率（与 asr_rt.TARGET_SR 一致：16kHz PCM16）
ASR_SAMPLE_RATE = 16000
#: ASR 阶段进度行最小间隔（秒，墙钟节流：全程心跳不超过该间隔）
ASR_STAGE_INTERVAL_S = 4.5
#: 喂入节奏倍速（相对音频实时）：流式 LLM-ASR 服务端处理速率实测约 8×
#: 实时（105s 音频收尾 flush 12.9s），5× 供给不会积压；若一次性泵入
#: 长音频，收尾 stop() 内部 join 会阻塞等服务端转写完全部积压（实测
#: 1501s 音频无进度卡住 91s+）。倍速喂入后喂入循环全程可停止（每片
#: 检查一次），收尾积压有界、stop 秒级完成。
FEED_REALTIME_FACTOR = 5.0
#: 收尾等待轮询粒度（秒）：等待识别服务返回期间的心跳/停止检查间隔
FINISH_WAIT_INTERVAL_S = 1.0
#: 断点续做向前回溯秒数：从已有字幕末尾向前回溯重识别，覆盖被中断半句
#: 的尾部上下文（流式 ASR 从句中起喂会漏句首音节；典型语速 5–7 字/秒
#: 下 3s 覆盖约半句到一句；长句场景可增大到 5s，见文档已知限制）
RESUME_OVERLAP_S = 3.0
#: 识别缓存元数据匹配容差（毫秒）：音轨时长差超过该值视为不同视频
CACHE_META_TOLERANCE_MS = 5000

#: 每片帧数（16kHz × 200ms = 3200 帧 PCM16）
CHUNK_FRAMES = ASR_SAMPLE_RATE * CHUNK_MS // 1000


@dataclass
class AsrSentence:
    """ASR 单句结果（毫秒时间戳，句末全量文本）。"""

    begin_ms: int
    end_ms: int
    text: str


@dataclass
class SentencePlan:
    """单句编排计划：ASR 句子 + 目标语言分行 + 对应原文块（块数与行数一致）。"""

    sentence: AsrSentence
    zh_lines: list[str]
    src_chunks: list[str]


class OneClickSubtitleError(RuntimeError):
    """一键字幕流程失败（携带已写入条数，供提示保留情况）。"""

    def __init__(self, message: str, written: int = 0) -> None:
        super().__init__(message)
        self.written = written


# ---------------------------------------------------------------------------
# 目标语言分行与原文对齐（纯函数，离线可测；默认中文，宽度/标点可配）
# ---------------------------------------------------------------------------

#: 句末标点（一级断行；断点跟随前段）；ASCII 句号由 _is_sentence_period 额外防护
_END_PUNCT = "。！？；?!;…."


def _is_sentence_period(text: str, index: int) -> bool:
    """ASCII 句号是否可作断点（外文分行用）。

    小数（两侧均为数字，如 3.14）不断；句号后必须是空白/引号/结尾，
    避免在 ``U.S.`` 这类无后继分隔的缩写内部误断。
    """
    prev = text[index - 1] if index > 0 else ""
    nxt = text[index + 1] if index + 1 < len(text) else ""
    if prev.isdigit() and nxt.isdigit():
        return False
    return index + 1 >= len(text) or nxt.isspace() or nxt in "\"'“”」』"


#: 句中标点（二级断行）
_MID_PUNCT = "，、,:：—~～·"
#: 原文切块的偏好断点（标点 + 空格；ASCII 句号同受 _is_sentence_period 防护）
_SRC_BREAK_CHARS = "。！？；，、,:：!?;…."


def count_chars(text: str) -> int:
    """行宽计量：非空白字符数（含标点，空白不计）。"""
    return sum(1 for ch in (text or "") if not ch.isspace())


def _split_at_breaks(text: str, breaks: str) -> list[str]:
    """按断点字符切分且断点跟随前段；无断点字符时原样返回（单元素）。

    ASCII 句号走 :func:`_is_sentence_period` 的额外防护（小数/缩写），
    仅外文分行路径会命中。
    """
    parts: list[str] = []
    start = 0
    for i, ch in enumerate(text):
        if ch in breaks and (ch != "." or _is_sentence_period(text, i)):
            parts.append(text[start : i + 1])
            start = i + 1
    if start < len(text):
        parts.append(text[start:])
    return parts if parts else [text]


def _is_ascii_word_char(ch: str) -> bool:
    """ASCII 字母/数字（词边界保护只针对 ASCII 词；CJK 按字符可断）。"""
    return ch.isascii() and ch.isalnum()


def _hard_split(text: str, max_chars: int) -> list[str]:
    """无标点/空格可断的长串兜底硬切；ASCII 词中间不落刀（顺延至词尾，
    该行可能超宽——词完整性优先于行宽，与需求确认一致）。总长不超过
    两倍行宽时按对半平衡切分（避免头重脚轻的断行）。"""
    total = count_chars(text)
    if total <= 2 * max_chars:
        half = (total + 1) // 2
        if half < max_chars:  # 平衡对半（≤2 倍行宽时），避免头重脚轻的断行
            return _hard_split(text, half)
    chunks: list[str] = []
    n = len(text)
    start = 0
    while start < n:
        seen = 0
        cut = -1
        for i in range(start, n):
            if not text[i].isspace():
                seen += 1
                if seen == max_chars:
                    cut = i
                    break
        if cut < 0 or cut + 1 >= n:
            chunks.append(text[start:])
            break
        # 调整切点：cut 与下一字符同为 ASCII 词字符时顺延至词尾
        end = cut
        while end + 1 < n and _is_ascii_word_char(text[end]) and _is_ascii_word_char(text[end + 1]):
            end += 1
        chunks.append(text[start : end + 1])
        start = end + 1
    return chunks


def split_zh_lines(zh: str, max_chars: int = MAX_LINE_CHARS) -> list[str]:
    """译文字幕文本 → 行列表（每行 ≤ max_chars 字，词边界尽力保护）。

    层级断行：整段可容纳则单行；否则依次按句末标点 → 句中标点 → 空格
    切分（已容纳的段保持整段不拆）；仍超宽的 CJK 长串硬切兜底（记
    warning），ASCII 词内不落刀。空/None 输入返回空列表。
    """
    text = (zh or "").strip()
    if not text:
        return []
    if count_chars(text) <= max_chars:
        return [text]
    parts = [text]
    for breaks in (_END_PUNCT, _MID_PUNCT, " "):
        nxt: list[str] = []
        for part in parts:
            if count_chars(part) <= max_chars:
                nxt.append(part)
            else:
                pieces = _split_at_breaks(part, breaks)
                nxt.extend(pieces if len(pieces) > 1 else [part])
        parts = nxt
    lines: list[str] = []
    for part in parts:
        if count_chars(part) <= max_chars:
            lines.append(part)
        else:
            logger.warning(
                "字幕分行兜底：长串无标点/空格可断，按 %d 字硬切（词边界尽力保护）",
                max_chars,
            )
            lines.extend(_hard_split(part, max_chars))
    return [p.strip() for p in lines if p.strip()]


def _nearest_break_index(src: str, target: int) -> int:
    """距 target 最近的合法切点（断点字符之后 / 空格之前）；无则 target。"""
    n = len(src)
    target = max(1, min(n - 1, target))
    for radius in range(n):
        for cand in (target - radius, target + radius):
            if cand < 1 or cand > n - 1:
                continue
            prev_ch = src[cand - 1]
            if (
                prev_ch in _SRC_BREAK_CHARS
                and (prev_ch != "." or _is_sentence_period(src, cand - 1))
            ) or src[cand] == " ":
                return cand
    return target


def split_src_aligned(src: str, weights: list[int]) -> list[str]:
    """原文按中文行字数加权切块（块数 = 行数；同句多行为近似对齐）。

    切点偏好原文标点/空格；原文短于行数时以空块补齐（ASS 渲染时空
    原文行不显示第二行，与 SubtitleEntry.render 的行为一致）。
    """
    src = (src or "").strip()
    n = len(weights)
    if n <= 1 or not src:
        return [src]
    total = max(1, sum(weights))
    acc = 0
    cuts: list[int] = []
    for weight in weights[:-1]:
        acc += weight
        target = round(len(src) * acc / total)
        cuts.append(_nearest_break_index(src, target))
    # 保证切点严格递增且为后续块留出至少 1 字符
    fixed: list[int] = []
    prev = 0
    for cut in cuts:
        prev = max(prev + 1, min(cut, len(src) - (n - len(fixed) - 1)))
        fixed.append(prev)
    blocks: list[str] = []
    start = 0
    for cut in fixed:
        blocks.append(src[start:cut].strip())
        start = cut
    blocks.append(src[start:].strip())
    while len(blocks) < n:
        blocks.append("")
    return blocks[:n]


# ---------------------------------------------------------------------------
# 时间编排（纯函数，离线可测）
# ---------------------------------------------------------------------------


def _tile_starts(begin_ms: int, end_ms: int, weights: list[int]) -> list[int]:
    """句 span 按行字数加权分摊行起点（严格递增；span=0 时逐行 +1ms）。"""
    total = max(1, sum(weights))
    span = max(0, int(end_ms) - int(begin_ms))
    starts: list[int] = []
    acc = 0
    for weight in weights:
        starts.append(int(begin_ms) + (span * acc) // total)
        acc += weight
    for i in range(1, len(starts)):
        if starts[i] <= starts[i - 1]:
            starts[i] = starts[i - 1] + 1
    return starts


def build_sentence_plans(sentences, lines_list) -> list[SentencePlan]:
    """句子 + 每句目标语言分行 → 编排计划（原文按行字数加权切块对应）。"""
    plans: list[SentencePlan] = []
    for sentence, zh_lines in zip(sentences, lines_list, strict=True):
        weights = [count_chars(line) for line in zh_lines]
        plans.append(
            SentencePlan(sentence, list(zh_lines), split_src_aligned(sentence.text, weights))
        )
    return plans


def plan_subtitle_entries(
    plans: list[SentencePlan], *, tail_free: bool = True
) -> list[SubtitleEntry]:
    """编排计划 → 字幕条目（按起点排序、互不重叠、显示时长规则生效）。

    行显示至下一行起点、至多 5 秒；末行在 ``tail_free=True``（整体末尾/
    最后一批）时同样放宽到 5 秒，批末行（``tail_free=False``）不越过句
    尾——下批首行起点未知，防跨批重叠。间隙充足时自动满足 ≥1 秒，紧
    邻后续行时允许短于 1 秒（防重叠优先，见模块 docstring）。
    """
    items: list[tuple[int, int, int, str, str]] = []  # (起点, 句尾, 字数, 中文, 原文)
    for plan in plans:
        weights = [count_chars(line) for line in plan.zh_lines]
        starts = _tile_starts(plan.sentence.begin_ms, plan.sentence.end_ms, weights)
        for k, line in enumerate(plan.zh_lines):
            chunk = plan.src_chunks[k] if k < len(plan.src_chunks) else ""
            items.append((starts[k], int(plan.sentence.end_ms), weights[k], line, chunk))
    items.sort(key=lambda item: item[0])  # 防御：跨句时间乱序时按起点排序
    entries: list[SubtitleEntry] = []
    count = len(items)
    for i, (start, sentence_end, _chars, zh, src) in enumerate(items):
        if i + 1 < count:
            gap = items[i + 1][0] - start
        elif tail_free:
            gap = MAX_DISPLAY_MS  # 无后续行：放宽到 5 秒上限（尽量长）
        else:
            gap = max(0, sentence_end - start)  # 批末行：不越过句尾
        end = start + max(1, min(MAX_DISPLAY_MS, gap))
        entries.append(SubtitleEntry(start, end, zh, src))
    return entries


# ---------------------------------------------------------------------------
# 时间戳 ASR 采集（dashscope 延迟导入；剪辑域槽保证不与同窗口任务并发）
# ---------------------------------------------------------------------------


class DashscopeSentenceClient:
    """DashScope Recognition 流式客户端：收集句末事件（毫秒时间戳）。

    基址/鉴权处理与 :class:`video.asr_rt.OpenAICompatRealtimeASR` 相同
    （OpenAI 兼容基址 → DashScope WS 推理端点 + token 全局设置）；剪辑域
    槽保证与同一剪辑窗口的其它任务不并发，不阻塞前台 API。dashscope 延迟导入：
    依赖缺失时构造即抛 :class:`RuntimeError`。
    """

    def __init__(self, base_url: str, api_key: str, model: str, on_sentence=None) -> None:
        try:
            import dashscope
            from dashscope.audio.asr import Recognition, RecognitionResult
        except ImportError as exc:  # 与 asr_rt 的 find_spec 探测口径一致
            raise RuntimeError("dashscope 依赖未安装") from exc
        self._is_sentence_end = RecognitionResult.is_sentence_end
        self._on_sentence = on_sentence  # 每句到达回调（识别缓存写入用）
        self.sentences: list[AsrSentence] = []
        self.error: str | None = None
        self.callback_error: str | None = None
        dashscope.base_websocket_api_url = openai_base_url_to_ws_url(base_url)
        dashscope.api_key = api_key
        outer = self

        class _Bridge:  # 鸭子类型桥（不继承 RecognitionCallback，同 asr_rt）
            def on_open(self) -> None:
                pass

            def on_event(self, result) -> None:
                sentence = result.get_sentence()
                if not isinstance(sentence, dict) or not outer._is_sentence_end(sentence):
                    return  # 中间增量/心跳：只留句末全量结果
                text = str(sentence.get("text") or "").strip()
                if not text:
                    return
                begin_ms = int(sentence.get("begin_time") or 0)
                end_ms = int(sentence.get("end_time") or 0)
                # 可观测性：ASR 原始句子与时间戳落日志（诊断识别质量/
                # 判定漏句的必要观测点，见 2026-11-16 一键字幕诊断）
                logger.info("ASR 原始句子：%d-%dms %s", begin_ms, end_ms, text[:80])
                item = AsrSentence(begin_ms=begin_ms, end_ms=end_ms, text=text)
                outer.sentences.append(item)
                if outer._on_sentence is not None:
                    try:
                        outer._on_sentence(item)
                    except Exception as exc:  # 回调异常不可中断 SDK 接收线程：
                        # 记录后在采集结束时统一收敛为失败（防静默丢缓存）
                        outer.callback_error = f"识别缓存写入失败：{exc}"
                        logger.exception("识别缓存写入回调失败（将在采集结束时上报）")

            def on_error(self, result) -> None:
                outer.error = str(
                    getattr(result, "message", None)
                    or getattr(result, "code", None)
                    or "识别服务返回错误"
                )

            def on_complete(self) -> None:
                pass

            def on_close(self) -> None:
                pass

        self._recognition = Recognition(
            model=model,
            format="pcm",
            sample_rate=ASR_SAMPLE_RATE,
            callback=_Bridge(),
        )

    def start(self) -> None:
        """开启流式识别任务；连接失败/服务端拒绝包装为可读 RuntimeError。"""
        try:
            self._recognition.start()
        except Exception as exc:  # 建连超时/鉴权拒绝/任务创建失败等
            raise RuntimeError(f"语音识别连接失败：{exc}") from exc

    def send(self, pcm: bytes) -> None:
        """送入一片 PCM16 音频。"""
        self._recognition.send_audio_frame(pcm)

    def stop(self) -> None:
        """结束识别并等待尾部结果 flush（SDK 内部 join 接收线程）。"""
        try:
            self._recognition.stop()
        except Exception:  # pragma: no cover - 已停止等场景（InvalidParameter）
            logger.debug("关闭一键字幕识别会话失败（忽略）", exc_info=True)


def collect_sentences(
    wav_bytes: bytes,
    *,
    base_url: str,
    api_key: str,
    model: str,
    client_factory=None,
    on_progress=None,
    on_sentence=None,
    is_stopped=None,
    sleep_fn=None,
    finish_poll_s: float | None = None,
) -> tuple[list[AsrSentence], bool]:
    """整段 wav → 句子列表；返回 ``(句子, 是否被中断)``。

    标准库 ``wave`` 解析 PCM16 帧并按 :data:`CHUNK_FRAMES`（约 200ms）
    分片，以 :data:`FEED_REALTIME_FACTOR` 倍速节奏喂入（流式模型按
    实时量级供给，避免服务端积压；与一次性泵入相比，停止请求始终能在
    分片间隔内被检查），逐片经 ``on_progress(sent_s, total_s,
    sentence_count)`` 上报心跳；``on_sentence(sentence)`` 在每句到达时
    触发（识别缓存逐条落盘用，经工厂透传给客户端回调），回调异常收敛
    为 :class:`RuntimeError`（防静默丢缓存）。喂完后收尾（SDK ``stop()`` 内部 join
    接收线程、等服务端 flush 剩余结果，耗时不可控）放到看门狗线程执
    行：本线程每 :data:`FINISH_WAIT_INTERVAL_S` 秒轮询一次，期间继续
    上报「等待识别服务返回」心跳并检查 ``is_stopped``——停止请求在
    两个轮询周期内放弃收尾直接返回中断（目标 ≤2 秒），SDK 收尾在后台
    守护线程自行完成。识别服务错误（含连接失败）抛 :class:`RuntimeError`。
    ``client_factory``/``sleep_fn``/``finish_poll_s`` 仅供离线测试注入
    （替身需接受 ``on_sentence`` 关键字参数）。
    """
    if is_stopped is not None and is_stopped():
        return [], True
    factory = client_factory or DashscopeSentenceClient
    client = factory(base_url, api_key, model, on_sentence=on_sentence)
    try:
        client.start()
    except Exception as exc:
        raise RuntimeError(f"语音识别连接失败：{exc}") from exc
    stopped = False
    abandoned = False
    total_s = 0.0
    poll_s = FINISH_WAIT_INTERVAL_S if finish_poll_s is None else finish_poll_s
    sleep = sleep_fn or time.sleep
    sentences_of = lambda: len(getattr(client, "sentences", []) or [])  # noqa: E731
    finish_done = threading.Event()

    def _finish() -> None:
        # SDK stop() 内部 join 接收线程（等服务端 flush），耗时不可控；
        # 放守护线程执行，主流程最多轮询等待，放弃后后台自行收尾
        try:
            client.stop()
        finally:
            finish_done.set()

    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as reader:
            rate = reader.getframerate() or ASR_SAMPLE_RATE
            bytes_per_frame = max(1, reader.getsampwidth() * reader.getnchannels())
            total_frames = reader.getnframes()
            total_s = total_frames / rate if rate else 0.0
            chunk_seconds = CHUNK_MS / 1000.0 / FEED_REALTIME_FACTOR
            feed_started = time.monotonic()
            sent_frames = 0
            chunk_index = 0
            while True:
                if is_stopped is not None and is_stopped():
                    stopped = True
                    break
                chunk = reader.readframes(CHUNK_FRAMES)
                if not chunk:
                    break
                client.send(chunk)
                chunk_index += 1
                # 倍速节奏：按目标时刻推进，避免 sleep 漂移累计
                delay = feed_started + chunk_index * chunk_seconds - time.monotonic()
                if delay > 0:
                    sleep(delay)
                sent_frames += len(chunk) // bytes_per_frame
                if on_progress is not None and total_s > 0:
                    on_progress(min(sent_frames / rate, total_s), total_s, sentences_of())
        # 收尾阶段：喂入结束（含停止）后统一走看门狗 stop，等待期间
        # 持续心跳 + 停止检查（stopped=True 时首次轮询即放弃，≤2s）
        threading.Thread(target=_finish, name="one-click-asr-finish", daemon=True).start()
        while not finish_done.wait(poll_s):
            if is_stopped is not None and is_stopped():
                abandoned = True  # 放弃等待：SDK 收尾在后台守护线程自行完成
                break
            if on_progress is not None and total_s > 0:
                on_progress(total_s, total_s, sentences_of())
    except BaseException:
        client.stop()  # 异常路径兜底关闭会话（罕见路径，允许阻塞）
        raise
    if stopped or abandoned:
        return [], True
    error = getattr(client, "error", None)
    if error:
        raise RuntimeError(f"语音识别失败：{error}")
    callback_error = getattr(client, "callback_error", None)
    if callback_error:
        raise RuntimeError(callback_error)
    return list(getattr(client, "sentences", []) or []), False


# ---------------------------------------------------------------------------
# 分组批量翻译（编号协议 +「/」分行标记；协议失败回退逐句）
# ---------------------------------------------------------------------------

#: 字幕翻译人设与输出协议见 :mod:`renpy_overlay.prompts`（此处再导出，配置键默认值同源）

#: 批量回复行协议：「编号|译文」（｜与中英冒号容错；句点编号不匹配——
#: 那是模型复读输入格式的形态，交由逐句回退处理）
_BATCH_LINE_RE = re.compile(r"^(\d+)\s*[|｜:：]\s*(.+)$")


def parse_batch_reply(
    reply: str, count: int, max_chars: int = MAX_LINE_CHARS
) -> list[list[str]] | None:
    """批量译文协议解析 → 每条分行列表。

    任何不符（编号缺失/重复、空译文、某行超过 ``max_chars``）返回 ``None``，
    调用方整批回退逐句翻译（与计划确认的协议一致：超宽不做行内修复）。
    ``max_chars`` 来自配置 ``subtitle_max_line_chars``，默认 16（中文口径）。
    """
    numbered: dict[int, str] = {}
    for raw in (reply or "").replace("\r\n", "\n").split("\n"):
        match = _BATCH_LINE_RE.match(raw.strip())
        if match is None:
            continue
        index = int(match.group(1))
        text = match.group(2).strip()
        if not text or index in numbered:
            return None
        numbered[index] = text
    if set(numbered) != set(range(1, count + 1)):
        return None
    result: list[list[str]] = []
    for index in range(1, count + 1):
        pieces = [p.strip() for p in re.split(r"[/／]", numbered[index]) if p.strip()]
        if not pieces or any(count_chars(p) > max_chars for p in pieces):
            return None
        result.append(pieces)
    return result


def translate_batch(
    texts: list[str],
    *,
    base_url: str,
    api_key: str,
    model: str,
    timeout: float,
    enable_thinking: bool,
    reasoning_effort: str,
    system_prompt: str = SUBTITLE_ZH_SYSTEM_PROMPT,
    max_chars: int = MAX_LINE_CHARS,
    protocol_disabled: bool = False,
    on_protocol_failure=None,
    translate_fn=None,
) -> list[list[str]]:
    """翻译一组（单次编号请求；协议失败回退逐句）→ 每句分行列表。

    ``system_prompt``/``max_chars`` 来自配置（一键字幕两键），默认值与历史一致；
    批量与逐句回退必须用同一提示词，否则协议失败后会出现语言混杂。

    ``translate_fn`` 仅供离线测试注入（默认 :func:`translator.translate_text`）。
    逐句回退再走 :func:`split_zh_lines` 确定性分行兜底。

    ``protocol_disabled``：本轮已判定协议不可用（上组协议失败）时跳过批量请求，
    直接逐句翻译，避免每组浪费一次注定失败的调用（由上游置位）。
    ``on_protocol_failure``：模型返回内容但不符合编号协议时回调（网络错误不触发），
    供上游置位 ``protocol_disabled``。
    """
    call_translate = translate_fn or translate_text
    common = dict(
        base_url=base_url,
        api_key=api_key,
        model=model,
        timeout=timeout,
        enable_thinking=enable_thinking,
        reasoning_effort=reasoning_effort,
    )
    if not protocol_disabled:
        numbered = "\n".join(f"{i}. {t}" for i, t in enumerate(texts, 1))
        reply = None
        try:
            reply = call_translate(numbered, system_prompt=system_prompt, **common)
        except TranslationError:
            # 批量请求失败（不可达/协议异常）：回退逐句；单句仍失败才向上抛
            logger.warning("一键字幕批量翻译失败，回退逐句翻译（%d 条）", len(texts))
        if reply:
            parsed = parse_batch_reply(reply, len(texts), max_chars=max_chars)
            if parsed is not None:
                return parsed
            logger.warning("一键字幕批量协议不符，回退逐句翻译（%d 条）", len(texts))
            if on_protocol_failure is not None:
                on_protocol_failure()
    results: list[list[str]] = []
    for text in texts:
        results.append(
            split_zh_lines(
                str(call_translate(text, system_prompt=system_prompt, **common)),
                max_chars=max_chars,
            )
        )
    return results


def iter_translate_batches(
    texts: list[str],
    *,
    base_url: str,
    api_key: str,
    model: str,
    timeout: float,
    enable_thinking: bool,
    reasoning_effort: str,
    system_prompt: str = SUBTITLE_ZH_SYSTEM_PROMPT,
    max_chars: int = MAX_LINE_CHARS,
    batch_size: int = TRANSLATE_BATCH_SIZE,
    translate_fn=None,
    is_stopped=None,
):
    """按组翻译逐组产出 ``(组起始下标, 组文本, 组分行结果)``；中断即停止。

    生成器形态让调用方在组间落盘（逐批追加 + flush，中断保留已写内容）。
    ``system_prompt``/``max_chars`` 透传给 :func:`translate_batch`；
    首次协议失败后本轮不再尝试批量（避免每组浪费一次注定失败的请求）。
    """
    common = dict(
        base_url=base_url,
        api_key=api_key,
        model=model,
        timeout=timeout,
        enable_thinking=enable_thinking,
        reasoning_effort=reasoning_effort,
    )
    protocol_broken = False

    def _mark_protocol_broken() -> None:
        nonlocal protocol_broken
        protocol_broken = True

    for start in range(0, len(texts), max(1, batch_size)):
        if is_stopped is not None and is_stopped():
            return
        group = list(texts[start : start + batch_size])
        yield (
            start,
            group,
            translate_batch(
                group,
                system_prompt=system_prompt,
                max_chars=max_chars,
                protocol_disabled=protocol_broken,
                on_protocol_failure=_mark_protocol_broken,
                translate_fn=translate_fn,
                **common,
            ),
        )


# ---------------------------------------------------------------------------
# 主流程（纯逻辑、依赖可注入，离线测试不触网/不启 Qt）
# ---------------------------------------------------------------------------


def format_mmss(ms: int) -> str:
    """毫秒 → ``mm:ss``（日志可核对显示）。"""
    total = max(0, int(ms)) // 1000
    return f"{total // 60:02d}:{total % 60:02d}"


def read_resume_point(subtitle_path: str) -> tuple[bool, int, int]:
    """读取断点续做状态：返回 ``(文件是否存在, 续做起点毫秒, 已有条目数)``。

    续做起点 = 已有条目的**最大结束时间**（句末时间对齐，非文件顺序）。
    文件不存在 → ``(False, 0, 0)``（全新制作）；文件存在但解析为 0 条
    （仅字幕头/损坏）→ ``(True, 0, 0)``（从头识别但**不重写头**）；读
    取失败抛 :class:`OneClickSubtitleError`（调用方提示后中止）。
    """
    path = Path(subtitle_path)
    if not path.is_file():
        return False, 0, 0
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise OneClickSubtitleError(f"读取已有字幕失败：{exc}") from exc
    entries = parse_ass(text)
    resume_end = max((entry.end_ms for entry in entries), default=0)
    return True, max(0, resume_end), len(entries)


# ---------------------------------------------------------------------------
# 识别缓存（JSON Lines）：两阶段流程的阶段一产物 / 阶段二数据源
# ---------------------------------------------------------------------------


@dataclass
class CacheState:
    """识别缓存状态（:func:`read_cache_state` 的结果）。"""

    exists: bool  # 缓存文件是否存在
    complete: bool  # 识别阶段是否已完成（出现 status=complete 行）
    ass_done: bool  # 字幕是否已从完整缓存生成过（status=ass_done）
    resume_end_ms: int  # 已有句子的最大结束时间（续做起点）
    sentence_count: int  # 已有句子数
    meta: dict | None  # 元数据行内容（无文件/损坏为 None）


def cache_path_for(subtitle_path: str) -> str:
    """由 ASS 字幕路径推导识别缓存路径（唯一推导点）：``X.ass → X.ass.cache``。"""
    return subtitle_path + ".cache"


def _iter_cache_items(text: str):
    """逐行解析缓存 JSONL；损坏行跳过并记 warning（局部损坏不影响其余）。"""
    for raw in text.replace("\r\n", "\n").split("\n"):
        line = raw.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            logger.warning("识别缓存存在损坏行，已跳过：%s", line[:80])
            continue
        if isinstance(item, dict):
            yield item


def read_cache_state(cache_path: str) -> CacheState:
    """读取识别缓存状态；文件不存在 → ``exists=False``。

    status 以最后一条 status 行为准（追加式，不原地改写）；损坏行跳过
    （见 :func:`_iter_cache_items`）；读取失败（OSError）抛
    :class:`OneClickSubtitleError`（调用方走错误通道中止）。
    """
    path = Path(cache_path)
    if not path.is_file():
        return CacheState(
            exists=False,
            complete=False,
            ass_done=False,
            resume_end_ms=0,
            sentence_count=0,
            meta=None,
        )
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise OneClickSubtitleError(f"读取识别缓存失败：{exc}") from exc
    complete = False
    ass_done = False
    resume_end = 0
    sentence_count = 0
    meta = None
    for item in _iter_cache_items(text):
        kind = str(item.get("type") or "")
        if kind == "meta":
            meta = item
        elif kind == "sentence":
            sentence_count += 1
            resume_end = max(resume_end, int(item.get("end_ms") or 0))
        elif kind == "status":
            value = str(item.get("value") or "")
            complete = complete or value in ("complete", "ass_done")
            ass_done = ass_done or value == "ass_done"
    return CacheState(
        exists=True,
        complete=complete,
        ass_done=ass_done,
        resume_end_ms=max(0, resume_end),
        sentence_count=sentence_count,
        meta=meta,
    )


def match_cache_meta(
    state: CacheState, video_path: str, duration_ms: int, model: str
) -> tuple[bool, str, list[str]]:
    """校验缓存元数据与本轮信息；返回 ``(是否匹配, 不匹配原因, 警告列表)``。

    音轨时长差超过 :data:`CACHE_META_TOLERANCE_MS` → 不匹配（可能不是
    同一视频的缓存，调用方应备份旧缓存后从头识别）；视频路径不同（移
    动过文件）与模型名不同 → 仅警告并继续（基名相同视为同一视频；换
    模型为用户主动行为）。缓存无 meta（旧格式/损坏）视为匹配（容错）。
    """
    if state.meta is None:
        return True, "", []
    warnings: list[str] = []
    cached_path = str(state.meta.get("video_path") or "")
    cached_duration = int(state.meta.get("audio_duration_ms") or 0)
    cached_model = str(state.meta.get("model") or "")
    if cached_path and cached_path != video_path:
        warnings.append(
            f"识别缓存的视频路径与当前不一致（缓存：{cached_path}），视为移动过文件并继续续做"
        )
    if cached_model and model and cached_model != model:
        warnings.append(
            f"识别缓存的 ASR 模型与当前不一致（缓存：{cached_model}，当前：{model}），"
            f"前后识别风格可能存在差异"
        )
    mismatch_reason = ""
    if cached_duration and abs(cached_duration - int(duration_ms)) > CACHE_META_TOLERANCE_MS:
        mismatch_reason = (
            f"音轨时长不一致（缓存 {cached_duration}ms，当前 {int(duration_ms)}ms），"
            f"可能不是同一视频的识别缓存"
        )
    return (not mismatch_reason), mismatch_reason, warnings


def load_cache_sentences(cache_path: str) -> list[AsrSentence]:
    """读取缓存中的全部句子（阶段二数据源；损坏行跳过，保持到达顺序）。"""
    path = Path(cache_path)
    if not path.is_file():
        return []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise OneClickSubtitleError(f"读取识别缓存失败：{exc}") from exc
    sentences: list[AsrSentence] = []
    for item in _iter_cache_items(text):
        if str(item.get("type") or "") != "sentence":
            continue
        sentences.append(
            AsrSentence(
                begin_ms=int(item.get("begin_ms") or 0),
                end_ms=int(item.get("end_ms") or 0),
                text=str(item.get("text") or ""),
            )
        )
    return sentences


class CacheWriter:
    """识别缓存追加写入器：每条追加后立即 flush（进程中断零丢失）。

    首次创建时写入 meta 行（续做追加时不重复）；状态以追加 status 行
    表达（JSONL 只追加不原地改写，读取方以末条为准）。
    """

    def __init__(self, cache_path: str, meta: dict, *, write_meta: bool = True) -> None:
        self._handle = open(cache_path, "a", encoding="utf-8")
        self._closed = False
        try:
            if write_meta:
                self._write_line({"type": "meta", **meta})
        except OSError as exc:
            self._handle.close()
            raise OneClickSubtitleError(f"识别缓存创建失败：{exc}") from exc

    def _write_line(self, item: dict) -> None:
        self._handle.write(json.dumps(item, ensure_ascii=False) + "\n")
        self._handle.flush()  # 每条追加后立即落盘（进程中断零丢失）

    def append_sentence(self, sentence: AsrSentence) -> None:
        """追加一条句子识别结果并立即 flush；关闭后静默忽略。"""
        if self._closed:
            return
        self._write_line(
            {
                "type": "sentence",
                "begin_ms": sentence.begin_ms,
                "end_ms": sentence.end_ms,
                "text": sentence.text,
            }
        )

    def mark_complete(self) -> None:
        """标记识别阶段完成（句子全集已定，阶段二可随时重放）。"""
        if self._closed:
            return
        self._write_line({"type": "status", "value": "complete"})

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._handle.close()


def append_cache_status(cache_path: str, value: str) -> None:
    """向缓存追加状态行（只追加不改写）；失败仅记日志，不影响字幕结果。"""
    try:
        with open(cache_path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "status", "value": value}, ensure_ascii=False) + "\n")
            handle.flush()
    except OSError as exc:
        logger.warning("识别缓存状态写入失败（忽略）：%s", exc)


def run_one_click(
    *,
    video_path: str,
    duration_ms: int,
    subtitle_path: str,
    config,
    translate_fn=None,
    asr_collector=None,
    extract_fn=None,
    stage=None,
    progress=None,
    is_stopped=None,
) -> int:
    """一键字幕主流程（两阶段），返回本次写入条数。

    ``translate_fn``/``asr_collector``/``extract_fn`` 仅供离线测试注入；
    ``stage(line)`` 上报阶段进度行（含喂入/等待收尾心跳，间隔不超过
    :data:`ASR_STAGE_INTERVAL_S`）、``progress(done, total, note)`` 上报
    翻译进度（done/total 均为句子数，note 附带已写行数）——worker 分别
    桥接到日志面板的两类信号。

    **两阶段流程**：阶段一（识别）把 ASR 句子级结果逐条追加写入识别缓
    存（:func:`cache_path_for`，JSON Lines，每条立即 flush，进程中断零
    丢失），中断只保留缓存、不碰 ASS；识别正常收尾后标记缓存 complete。
    阶段二（编排）统一读取缓存，执行分行、原文对齐、分组批量翻译与
    时间轴分配，生成最终 ASS（完整重建：头段 + 全部条目，识别缓存完
    整时随时可重放）。

    **断点续做**：缓存存在时以缓存为主数据源——partial 从最大结束时间
    向前回溯 :data:`RESUME_OVERLAP_S` 秒重识别（流式 ASR 从句中起喂会
    漏句首音节），新句平移到绝对时间轴并丢弃 ``end <= 续做起点`` 的重
    叠句（句末时间对齐去重）后追加进缓存；complete 则跳过识别直接从
    缓存重放阶段二。缓存不存在而 ASS 有条目时按 ASS 末尾兜底续做
    （:func:`read_resume_point`）。缓存已从完整识别生成过字幕且 ASS 仍
    在（status=ass_done）时提示已完成并返回。

    元数据（视频路径/音轨时长/模型名）与本轮不一致时：时长不一致 →
    旧缓存改名 .bak 后从头识别（路径/模型不一致仅警告继续，见
    :func:`match_cache_meta`）。音频提取失败/空识别/续做起点越界/缓存
    损坏抛 :class:`RuntimeError`；缓存与字幕读写失败抛
    :class:`OneClickSubtitleError`——均由调用方写入错误通道。
    """
    stopped = is_stopped or (lambda: False)
    emit_stage = stage or (lambda line: None)
    emit_progress = progress or (lambda done, total, note: None)
    extract = extract_fn or extract_wav
    total_s_all = max(1, duration_ms) / 1000.0

    # ---- 阶段 0：状态判定（识别缓存为主，ASS 兜底） ------------------------
    cache_path = cache_path_for(subtitle_path)
    state = read_cache_state(cache_path)
    if state.exists:
        matched, mismatch_reason, meta_warnings = match_cache_meta(
            state, video_path, duration_ms, getattr(config, "model_asr_rt", "")
        )
        for line in meta_warnings:
            emit_stage(f"一键字幕：{line}")
        if not matched:
            backup_path = cache_path + ".bak"
            try:
                Path(cache_path).replace(backup_path)
            except OSError as exc:
                raise OneClickSubtitleError(
                    f"识别缓存与本轮视频信息不一致（{mismatch_reason}），"
                    f"且旧缓存改名失败：{exc}；请手动处理 "
                    f"{Path(cache_path).name} 后重试"
                ) from exc
            emit_stage(
                f"一键字幕：识别缓存与本轮视频信息不一致（{mismatch_reason}），"
                f"旧缓存已改名为 {Path(backup_path).name}，将从头识别"
            )
            state = read_cache_state(cache_path)
    if Path(subtitle_path).is_file():
        ass_exists, ass_end_ms, ass_entry_count = read_resume_point(subtitle_path)
    else:
        ass_exists, ass_end_ms, ass_entry_count = False, 0, 0

    resume_from = "none"  # none / cache / ass
    resume_end_ms = 0
    resume_start_ms = 0
    skip_recognition = False
    recognized_complete = False  # 缓存是否已包含句子全集（决定阶段二后是否标记 ass_done）
    if state.exists:
        resume_from = "cache"
        resume_end_ms = state.resume_end_ms
        if state.complete:
            skip_recognition = True  # 句子全集已定：跳过识别直接编排
            recognized_complete = True
    elif ass_exists and ass_entry_count:
        resume_from = "ass"
        resume_end_ms = ass_end_ms
    if resume_from != "none":
        resume_start_ms = max(0, resume_end_ms - int(RESUME_OVERLAP_S * 1000))
        if not skip_recognition and resume_end_ms >= max(1, duration_ms):
            raise RuntimeError(
                f"一键字幕失败：续做起点（{format_mmss(resume_end_ms)}）已不早于音频"
                f"总时长（{format_mmss(duration_ms)}），无可续做内容；"
                f"如需从头重做请删除识别缓存（{Path(cache_path).name}）与同名字幕文件"
            )
    if skip_recognition and ass_exists and ass_entry_count:
        emit_stage(
            f"一键字幕：字幕已生成且识别缓存完整（{state.sentence_count} 句）；"
            f"重做请删除同名字幕与识别缓存（{Path(cache_path).name}）"
        )
        return 0

    # ---- 阶段一：识别（唯一产出 = 识别缓存；中断不碰 ASS） -----------------
    asr_stopped = False
    sentences: list[AsrSentence] = []
    cache_writer = None
    if not skip_recognition:
        wav = extract(video_path=video_path, start_s=resume_start_ms / 1000.0, end_s=total_s_all)
        if wav is None:
            raise RuntimeError("一键字幕失败：音频提取失败（无音轨或解码失败）")
        asr_base_url, asr_model, asr_api_key = resolve_asr_rt_options(config)
        collector = asr_collector or collect_sentences
        stage_state = {"monotonic": 0.0, "start": time.monotonic()}

        def _on_asr_progress(sent_s: float, total_s: float, sentence_count: int) -> None:
            now = time.monotonic()
            if now - stage_state["monotonic"] < ASR_STAGE_INTERVAL_S:
                return
            stage_state["monotonic"] = now
            elapsed = now - stage_state["start"]
            if sent_s < total_s:
                emit_stage(
                    f"一键字幕：ASR 识别中 {sent_s:.0f}/{total_s:.0f} 秒"
                    f"（已识别 {sentence_count} 句，已用时 {elapsed:.0f} 秒）"
                )
            else:
                # 已送完全部音频、等待服务端返回剩余结果：与「无进展」
                # 区分开，让用户能判断任务存活
                emit_stage(
                    f"一键字幕：等待识别服务返回（已送 {total_s:.0f} 秒，"
                    f"已识别 {sentence_count} 句，已用时 {elapsed:.0f} 秒）"
                )

        if resume_from == "cache":
            emit_stage(
                f"一键字幕：检测到识别缓存 {state.sentence_count} 句，"
                f"续做起点 {format_mmss(resume_end_ms)}（向前回溯 {RESUME_OVERLAP_S:.0f} 秒）"
            )
        elif resume_from == "ass":
            emit_stage(
                f"一键字幕：检测到已有字幕 {ass_entry_count} 条（无识别缓存），"
                f"续做起点 {format_mmss(resume_end_ms)}（向前回溯 {RESUME_OVERLAP_S:.0f} 秒）"
            )
        emit_stage(f"一键字幕：开始识别（音频 {total_s_all:.0f} 秒）")
        cache_writer = CacheWriter(
            cache_path,
            meta={
                "video_path": video_path,
                "audio_duration_ms": int(duration_ms),
                "model": getattr(config, "model_asr_rt", ""),
            },
            write_meta=not state.exists,
        )

        def _on_sentence(sentence: AsrSentence) -> None:
            # 续做：平移到绝对时间轴 + 句末时间对齐去重（end <= 续做起点
            # 的回溯段旧句不写缓存）；写入缓存即最终事实，阶段二无需二次
            # 去重。每条追加后立即 flush（进程中断零丢失）
            item = sentence
            if resume_start_ms:
                item = AsrSentence(
                    begin_ms=sentence.begin_ms + resume_start_ms,
                    end_ms=sentence.end_ms + resume_start_ms,
                    text=sentence.text,
                )
            if resume_from != "none" and item.end_ms <= resume_end_ms:
                return
            if cache_writer is not None:
                cache_writer.append_sentence(item)

        try:
            sentences, asr_stopped = collector(
                wav,
                base_url=asr_base_url,
                api_key=asr_api_key,
                model=asr_model,
                on_progress=_on_asr_progress,
                on_sentence=_on_sentence,
                is_stopped=stopped,
            )
        except BaseException:
            cache_writer.close()  # 识别未完成：缓存保持 partial（不标 complete）
            raise
        else:
            if not asr_stopped:
                cache_writer.mark_complete()
                recognized_complete = True
            cache_writer.close()
        if resume_start_ms:
            sentences = [
                AsrSentence(
                    begin_ms=s.begin_ms + resume_start_ms,
                    end_ms=s.end_ms + resume_start_ms,
                    text=s.text,
                )
                for s in sentences
            ]
        if resume_from != "none":
            sentences = [s for s in sentences if s.end_ms > resume_end_ms]
            if not sentences and not asr_stopped:
                emit_stage("一键字幕：续做区间未产生新句（回溯段与已有字幕重叠）")
                return 0
        if asr_stopped:
            new_end = max((s.end_ms for s in sentences), default=0)
            cache_last_end = max(resume_end_ms if resume_from != "none" else 0, new_end)
            cached_total = (state.sentence_count if resume_from == "cache" else 0) + len(sentences)
            emit_stage(
                f"一键字幕已中断（识别阶段），缓存已保留 {cached_total} 句，"
                f"可从 {format_mmss(cache_last_end)} 续做"
            )
            return 0
        emit_stage(f"一键字幕：识别完成，本次 {len(sentences)} 句，开始编排翻译")
        if resume_from == "cache":
            # 缓存即句子全集（含续做前已识别句）：阶段二统一从缓存重放，
            # 旧句与新句一并编排，避免只写新增句造成条目缺失
            sentences = load_cache_sentences(cache_path)
            emit_stage(f"一键字幕：缓存共 {len(sentences)} 句，开始编排翻译")

    # ---- 阶段二：编排生成（分行 → 批量翻译 → 时间轴 → ASS） -----------------
    if skip_recognition:
        sentences = load_cache_sentences(cache_path)
        if not sentences:
            raise RuntimeError(
                "一键字幕失败：识别缓存完整但未读到任何句子（缓存可能损坏）；请删除识别缓存后重试"
            )
        emit_stage(f"一键字幕：识别缓存完整（{len(sentences)} 句），跳过识别直接编排翻译")
    if not sentences:
        scope = "续做起点之后的剩余音频" if resume_from != "none" else "音频"
        raise RuntimeError(f"一键字幕失败：{scope}未识别到语音内容")

    # 缓存识别完整 → 完整重建 ASS（从缓存重放，自愈上次编排中断的半成品）；
    # 其余（全新/续做新增）→ 追加模式保留已有条目
    rebuild_ass = skip_recognition
    header_needed = rebuild_ass or (
        not Path(subtitle_path).is_file() or Path(subtitle_path).stat().st_size == 0
    )
    try:
        sub_file = open(subtitle_path, "w" if rebuild_ass else "a", encoding="utf-8")
    except OSError as exc:
        raise OneClickSubtitleError(f"字幕文件创建失败：{exc}", 0) from exc
    written = 0
    translated = 0
    try:
        if header_needed:
            sub_file.write(ASS_HEADER)  # 头段一次（续做时文件已含头，不重复）
            sub_file.flush()
        # 分组批量翻译 + 逐批编排落盘（flush 中断保留；批末行不越句尾防跨批重叠）
        total = len(sentences)
        try:
            batches = iter_translate_batches(
                [s.text for s in sentences],
                base_url=config.api_base_url,
                api_key=config.api_key,
                model=config.model,
                timeout=config.api_timeout,
                enable_thinking=bool(config.enable_thinking),
                reasoning_effort=config.reasoning_effort,
                # 宿主配置未注入新字段（离线测试桩/旧调用）时回退内置默认
                system_prompt=getattr(config, "subtitle_system_prompt", SUBTITLE_ZH_SYSTEM_PROMPT),
                max_chars=getattr(config, "subtitle_max_line_chars", MAX_LINE_CHARS),
                translate_fn=translate_fn,
                is_stopped=stopped,
            )
            for offset, group_texts, lines in batches:
                plans = build_sentence_plans(sentences[offset : offset + len(group_texts)], lines)
                last_batch = offset + len(group_texts) >= total
                entries = plan_subtitle_entries(plans, tail_free=last_batch)
                for entry in entries:
                    sub_file.write(build_ass_dialogue(entry))
                sub_file.flush()  # 逐批落盘（中断保留）
                translated += len(group_texts)
                written += len(entries)
                emit_progress(translated, total, f"已写入 {written} 行")
        except TranslationError as exc:
            # EndpointUnavailable 是 TranslationError 子类，一并收敛
            raise OneClickSubtitleError(str(exc), written) from exc
        if recognized_complete:
            # 完整识别 + 编排成功：标记字幕已从完整缓存生成过（下次点击
            # 直接提示完成，不再重复翻译；写入失败仅记日志不影响字幕）
            append_cache_status(cache_path, "ass_done")
        if stopped():
            emit_progress(
                translated,
                total,
                f"已中断（编排阶段），保留已落盘 {written} 条"
                f"（识别缓存 {len(sentences)} 句已完整保留，再次点击将从缓存直接编排）",
            )
        else:
            total_entries = written if rebuild_ass else ass_entry_count + written
            emit_stage(f"一键字幕：本次新增 {written} 条，累计共 {total_entries} 条")
        return written
    except OSError as exc:
        raise OneClickSubtitleError(f"字幕文件写入失败：{exc}", written) from exc
    finally:
        sub_file.close()


# ---------------------------------------------------------------------------
# 后台线程（QThread；与 _SubtitleWorker 同模式）
# ---------------------------------------------------------------------------


class OneClickSubtitleWorker(QThread):
    """一键字幕后台线程：剪辑域槽占用 + 主流程执行 + 信号回主线程。

    进度可见性：``stage`` 信号携带 ASR 阶段进度行（墙钟节流），
    ``entry_progress`` 携带逐批翻译/落盘进度（携带第 N/总句数）——均
    回主线程写入日志面板进度通道（INFO 级恒可见，与制作字幕同口径）。
    """

    stage = pyqtSignal(str)  # 阶段进度行（开始识别/识别中/识别完成）
    entry_progress = pyqtSignal(int, int, str)  # (已落盘条数, 总句数, 说明)
    finished_ok = pyqtSignal(int)  # 成功条数
    failed = pyqtSignal(str)

    def __init__(
        self,
        *,
        video_path: str,
        duration_ms: int,
        subtitle_path: str,
        config,  # 宿主 Config（asr_rt 三键 + 翻译主链三键 + 超时/思考方言）
        api_acquire=None,
        api_release=None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._video_path = video_path
        self._duration_ms = duration_ms
        self._subtitle_path = subtitle_path
        self._config = config
        self._api_acquire = api_acquire
        self._api_release = api_release
        self._stop = False

    def stop(self) -> None:
        """制作中断（再次点击一键字幕按钮）：保留已落盘内容。"""
        self._stop = True

    def run(self) -> None:  # noqa: D102 - QThread 入口
        if self._api_acquire is not None:
            self._api_acquire()
        try:
            written = run_one_click(
                video_path=self._video_path,
                duration_ms=self._duration_ms,
                subtitle_path=self._subtitle_path,
                config=self._config,
                stage=self.stage.emit,
                progress=self.entry_progress.emit,
                is_stopped=lambda: self._stop,
            )
        except (TranslationError, RuntimeError) as exc:
            # OneClickSubtitleError/EndpointUnavailable 均为 RuntimeError 系，一并收敛
            message = str(exc)
            extra = getattr(exc, "written", 0)
            if extra > 0:
                message = f"{message}（已落盘 {extra} 条）"
            self.failed.emit(message)
            return
        finally:
            if self._api_release is not None:
                self._api_release()
        self.finished_ok.emit(written)
