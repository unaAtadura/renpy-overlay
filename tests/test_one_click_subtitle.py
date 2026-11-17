"""一键字幕模块单测（离线）：分行/编排/ASR采集/批量翻译/ASS兼容/主流程注入。

离线约定（项目规范）：不触网、不构造真实窗口/识别会话——ASR 采集经
``client_factory`` 注入替身，翻译经 ``translate_fn`` 注入，音轨经
``extract_fn`` 注入，主流程不实例化任何 Qt 对象。
"""

import io
import json
import logging
import threading
import time
import wave as wave_module
from pathlib import Path

import pytest

from renpy_overlay import config
from renpy_overlay.translator import TranslationError
from renpy_overlay.video.clip.editing.interfaces import ClipSegment
from renpy_overlay.video.clip.editing.subtitle import (
    ASS_HEADER,
    SubtitleEntry,
    build_ass,
    entries_to_segments,
    parse_ass,
)
from renpy_overlay.video.one_click_subtitle import (
    MAX_DISPLAY_MS,
    MAX_LINE_CHARS,
    SUBTITLE_ZH_SYSTEM_PROMPT,
    AsrSentence,
    CacheState,
    CacheWriter,
    OneClickSubtitleError,
    SentencePlan,
    append_cache_status,
    cache_path_for,
    collect_sentences,
    count_chars,
    format_mmss,
    iter_translate_batches,
    load_cache_sentences,
    match_cache_meta,
    parse_batch_reply,
    plan_subtitle_entries,
    read_cache_state,
    read_resume_point,
    run_one_click,
    split_src_aligned,
    split_zh_lines,
    translate_batch,
)


def _make_wav(seconds: float = 1.0, rate: int = 16000) -> bytes:
    """构造 16k 单声道 PCM16 静音 wav 字节（collect_sentences 的输入）。"""
    buf = io.BytesIO()
    with wave_module.open(buf, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(b"\x00\x00" * int(rate * seconds))
    return buf.getvalue()


def _write_ass(path: str, entries: list[SubtitleEntry]) -> None:
    """写入完整 ASS 文件（模拟上一次中断后遗留的字幕）。"""
    Path(path).write_text(build_ass(entries), encoding="utf-8")


class _FakeAsrClient:
    """collect_sentences 的注入替身：记录调用，返回预置句子。

    句子在每次 send() 时逐条经 ``on_sentence`` 回调发出（模拟到达时
    逐句写缓存的时序）。
    """

    created: list["_FakeAsrClient"] = []
    pending: list[AsrSentence] = []
    pending_error: str | None = None

    def __init__(self, base_url: str, api_key: str, model: str, on_sentence=None) -> None:
        self.base_url = base_url
        self.api_key = api_key
        self.model = model
        self._on_sentence = on_sentence
        self._emitted = 0
        self.started = False
        self.frames: list[bytes] = []
        self.stop_called = False
        self.sentences = list(_FakeAsrClient.pending)
        self.error = _FakeAsrClient.pending_error
        _FakeAsrClient.created.append(self)

    def start(self) -> None:
        self.started = True

    def send(self, pcm: bytes) -> None:
        self.frames.append(pcm)
        if self._on_sentence is not None and self._emitted < len(self.sentences):
            self._on_sentence(self.sentences[self._emitted])
            self._emitted += 1

    def stop(self) -> None:
        self.stop_called = True


class _FakeConfig:
    """宿主 Config 最小替身：asr_rt 三键 + 翻译主链 + 超时/思考方言。"""

    api_base_url_asr_rt = "https://asr.example/compatible-mode/v1"
    model_asr_rt = "fun-asr-realtime-2026-02-28"
    api_key_asr_rt = "sk-asr"
    api_base_url = "https://translate.example"
    model = "translator"
    api_key = "sk-tr"
    api_timeout = 30.0
    enable_thinking = False
    reasoning_effort = "none"


def _protocol_translate(text: str, **_kwargs) -> str:
    """回显式协议翻译替身：把编号输入原样转成「编号|译文」回复。"""
    lines = []
    for raw in text.split("\n"):
        num, _, content = raw.partition(". ")
        lines.append(f"{num}|{content}")
    return "\n".join(lines)


def _plan(begin: int, end: int, lines: list[str], src_text: str | None = None) -> SentencePlan:
    """构造单句编排计划（原文缺省为等长 s 串，切块与行一一对应）。"""
    src = src_text if src_text is not None else "s" * sum(count_chars(line) for line in lines)
    weights = [count_chars(line) for line in lines]
    return SentencePlan(AsrSentence(begin, end, src), list(lines), split_src_aligned(src, weights))


# ---------------------------------------------------------------------------
# 中文分行
# ---------------------------------------------------------------------------


class TestSplitZhLines:
    def test_short_single_line(self):
        assert split_zh_lines("你好世界") == ["你好世界"]

    def test_empty_and_none(self):
        assert split_zh_lines("") == []
        assert split_zh_lines(None) == []
        assert split_zh_lines("   ") == []

    def test_every_line_within_limit_and_content_kept(self):
        text = "今天天气非常不错。我们出去走走吧，顺便买点吃的。怎么样？"
        lines = split_zh_lines(text)
        assert lines
        assert all(count_chars(line) <= MAX_LINE_CHARS for line in lines)
        assert "".join(lines) == text  # 无空白文本：切分不丢字

    def test_fitting_segment_kept_whole(self):
        # 整段可容纳时不因标点而拆分
        assert split_zh_lines("你好。再见。") == ["你好。再见。"]

    def test_punctuation_preferred_over_hard_cut(self):
        text = "一二三四五六七八九十甲。二三三四五六七八九十甲乙丙丁。"
        assert split_zh_lines(text) == [
            "一二三四五六七八九十甲。",
            "二三三四五六七八九十甲乙丙丁。",
        ]

    def test_no_punct_hard_cut_balanced(self):
        text = "一二三四五六七八九十一二三四五六七八九十"  # 20 字无标点
        lines = split_zh_lines(text)
        assert len(lines) == 2  # 平衡对半（≤2 倍行宽），而非 16+4
        assert "".join(lines) == text
        assert all(count_chars(line) <= MAX_LINE_CHARS for line in lines)

    def test_ascii_word_not_broken(self):
        # ASCII 词内不落刀：整词必须出现在同一行（允许该行超宽）
        word = "testwordthatcannotbreak"
        lines = split_zh_lines(f"看看这个{word}单词")
        assert any(word in line for line in lines)

    def test_english_sentence_breaks_at_period(self):
        text = "Version 3.14 is ready. Please check it."
        lines = split_zh_lines(text, max_chars=30)
        assert lines == ["Version 3.14 is ready.", "Please check it."]
        assert "3.14" in lines[0]  # 小数内部不切

    def test_decimal_period_is_not_a_break(self):
        lines = split_zh_lines("pi is 3.14159 exactly", max_chars=8)
        assert "3.14159" in lines


def test_default_subtitle_prompt_and_width_match_config():
    """配置层默认值与一键字幕模块常量同源（防止副本漂移）。"""
    assert config.DEFAULT_SUBTITLE_MAX_LINE_CHARS == MAX_LINE_CHARS
    assert config.DEFAULT_SUBTITLE_SYSTEM_PROMPT == SUBTITLE_ZH_SYSTEM_PROMPT


class TestSplitSrcAligned:
    def test_single_line_returns_whole(self):
        src = "Hello world. How are you?"
        assert split_src_aligned(src, [5]) == [src]

    def test_block_count_matches_weights_and_keeps_words(self):
        src = "Hello world. How are you today my good friend?"
        blocks = split_src_aligned(src, [4, 6])
        assert len(blocks) == 2
        assert " ".join(blocks).split() == src.split()  # 单词不丢

    def test_cut_prefers_punctuation(self):
        assert split_src_aligned("AAAA。BBBBBBBBBB。", [2, 8]) == [
            "AAAA。",
            "BBBBBBBBBB。",
        ]

    def test_short_src_padded_to_line_count(self):
        assert len(split_src_aligned("短", [3, 3, 3])) == 3

    def test_empty_src(self):
        assert split_src_aligned("", [2, 3]) == [""]
        assert split_src_aligned(None, [2]) == [""]


# ---------------------------------------------------------------------------
# 时间编排
# ---------------------------------------------------------------------------


class TestPlanSubtitleEntries:
    def test_single_line_tail_extends_to_five_seconds(self):
        entries = plan_subtitle_entries([_plan(0, 3200, ["一二三四五六七八九十甲乙丙丁"])])
        assert [(e.start_ms, e.end_ms) for e in entries] == [(0, MAX_DISPLAY_MS)]

    def test_continuous_lines_track_speech_pace(self):
        # 连续语音（200ms/字 正常语速）：行显示至下一行起点 → 阅读速度 5 字/秒；
        # 末行后无后续行：放宽到 5 秒上限（尽量长）
        plans = [
            _plan(0, 1600, ["一二三四五六七八"]),
            _plan(1600, 3600, ["一二三四五六七八九十"]),
        ]
        entries = plan_subtitle_entries(plans)
        assert [(e.start_ms, e.end_ms) for e in entries] == [
            (0, 1600),
            (1600, 1600 + MAX_DISPLAY_MS),
        ]
        speed = count_chars(entries[0].text_zh) / ((entries[0].end_ms - entries[0].start_ms) / 1000)
        assert 5.0 <= speed <= 7.0  # 需求：约 5–7 字/秒（连续文本）

    def test_multiline_sentence_tiles_span(self):
        lines = ["一二三四五六七八九十甲乙丙丁", "戊己庚辛"]  # 14 + 4 字
        entries = plan_subtitle_entries([_plan(0, 4000, lines)])
        assert [(e.start_ms, e.end_ms) for e in entries] == [
            (0, 3111),  # 下一行起点 = 4000×14/18 = 3111
            (3111, 8111),  # 末行：放宽 5s → 3111+5000
        ]
        assert [e.text_zh for e in entries] == lines
        assert [e.text_src for e in entries] == ["s" * 14, "s" * 4]  # 原文块对应

    def test_never_overlaps_and_sorted(self):
        plans = [
            _plan(0, 4000, ["一二三四五六七八九十甲乙丙丁", "戊己庚辛壬癸"]),
            _plan(4500, 6000, ["好了"]),
        ]
        entries = plan_subtitle_entries(plans)
        starts = [e.start_ms for e in entries]
        assert starts == sorted(starts)
        for prev, nxt in zip(entries, entries[1:], strict=False):
            assert prev.end_ms <= nxt.start_ms

    def test_batch_boundary_last_line_clamped_to_sentence_end(self):
        entries = plan_subtitle_entries(
            [_plan(0, 2000, ["一二三四五六七八九十甲乙丙丁"])], tail_free=False
        )
        assert entries[0].end_ms == 2000  # 不越过句尾（下批首行起点未知）

    def test_tight_neighbor_shorter_than_floor_is_allowed(self):
        # 紧邻后续行（间隙 < 1s）：防重叠优先，允许短于 1 秒下限
        plans = [_plan(0, 600, ["一二三"]), _plan(600, 3600, ["一二三四五六七八九十"])]
        entries = plan_subtitle_entries(plans)
        assert entries[0].end_ms == 600


# ---------------------------------------------------------------------------
# ASR 采集（注入替身）
# ---------------------------------------------------------------------------


class TestCollectSentences:
    def setup_method(self) -> None:
        _FakeAsrClient.created = []
        _FakeAsrClient.pending = []
        _FakeAsrClient.pending_error = None

    def _collect(
        self,
        wav=None,
        is_stopped=None,
        on_progress=None,
        sleep_fn=None,
        finish_poll_s=None,
        client_factory=None,
    ):
        return collect_sentences(
            wav if wav is not None else _make_wav(1.0),
            base_url="https://asr.example/compatible-mode/v1",
            api_key="sk",
            model="fun-asr-realtime-2026-02-28",
            client_factory=client_factory or _FakeAsrClient,
            on_progress=on_progress,
            is_stopped=is_stopped,
            sleep_fn=sleep_fn,
            finish_poll_s=finish_poll_s,
        )

    def test_collects_sentences_in_order(self):
        pending = [AsrSentence(0, 1500, "你好"), AsrSentence(2000, 3500, "再见")]
        _FakeAsrClient.pending = pending
        sentences, stopped = self._collect()
        assert stopped is False
        assert sentences == pending
        client = _FakeAsrClient.created[0]
        assert client.started and client.stop_called
        assert len(client.frames) == 5  # 1s / 200ms = 5 片

    def test_interrupted_before_start(self):
        assert self._collect(is_stopped=lambda: True) == ([], True)
        assert _FakeAsrClient.created == []  # 未创建识别会话

    def test_interrupted_midway(self):
        state = {"checks": 0}

        def stop_after_third():
            state["checks"] += 1
            return state["checks"] > 2

        _FakeAsrClient.pending = [AsrSentence(0, 100, "部分")]
        sentences, stopped = self._collect(is_stopped=stop_after_third)
        assert stopped is True and sentences == []
        assert len(_FakeAsrClient.created[0].frames) == 1  # 检查在前、喂片在后

    def test_error_raises_after_stop(self):
        _FakeAsrClient.pending_error = "配额不足"
        with pytest.raises(RuntimeError, match="配额不足"):
            self._collect()

    def test_progress_reports_seconds_and_sentence_count(self):
        _FakeAsrClient.pending = [AsrSentence(0, 100, "x")]
        calls: list[tuple[float, float, int]] = []
        self._collect(on_progress=lambda sent, total, n: calls.append((sent, total, n)))
        assert calls
        assert calls[-1][0] == pytest.approx(1.0)
        assert calls[-1][1] == pytest.approx(1.0)
        assert calls[-1][2] == 1  # 心跳携带已识别句数

    def test_feed_paced_by_realtime_factor(self):
        # 倍速节奏喂入：1s 音频 / 5× → 每片等待约 0.04s（防服务端积压，
        # 停止请求始终能在分片间隔内被检查）
        sleeps: list[float] = []
        sentences, stopped = self._collect(sleep_fn=sleeps.append)
        assert (sentences, stopped) == ([], False)
        assert len(sleeps) == 5
        assert sleeps[0] == pytest.approx(0.04, abs=0.02)
        assert sleeps[-1] == pytest.approx(0.20, abs=0.05)

    def test_finish_wait_heartbeat_then_abandon_within_two_seconds(self):
        # 收尾 stop 阻塞期间：等待心跳持续上报（sent==total 区分「请求
        # 在途等待」）；停止请求在轮询粒度内放弃收尾（≤2 秒）
        release = threading.Event()
        stops = {"n": 0}

        class _StuckStopClient(_FakeAsrClient):
            def stop(self):
                stops["n"] += 1
                release.wait(2.0)

        _FakeAsrClient.pending = [AsrSentence(0, 100, "x")]
        state = {"checks": 0}

        def stop_after_ten():
            state["checks"] += 1
            return state["checks"] > 10

        heartbeats: list[tuple[float, float, int]] = []
        started = time.monotonic()
        sentences, stopped = collect_sentences(
            _make_wav(1.0),
            base_url="u",
            api_key="k",
            model="m",
            client_factory=_StuckStopClient,
            on_progress=lambda sent, total, n: heartbeats.append((sent, total, n)),
            is_stopped=stop_after_ten,
            finish_poll_s=0.05,
        )
        elapsed = time.monotonic() - started
        release.set()
        assert (sentences, stopped) == ([], True)
        assert stops["n"] == 1  # 收尾 stop 在看门狗线程执行
        assert elapsed < 2.0  # 停止响应目标 ≤2 秒
        waiting = [h for h in heartbeats if abs(h[0] - 1.0) < 1e-6 and abs(h[1] - 1.0) < 1e-6]
        assert waiting  # 等待识别服务返回阶段的心跳已上报
        assert all(h[2] == 1 for h in waiting)

    def test_start_failure_raises_readable(self):
        class _FailStart:
            def __init__(self, base_url, api_key, model, on_sentence=None):
                pass

            def start(self):
                raise RuntimeError("websocket handshake timeout")

        with pytest.raises(RuntimeError, match="语音识别连接失败"):
            self._collect(client_factory=_FailStart)


class TestReadResumePoint:
    def test_missing_file(self, tmp_path):
        assert read_resume_point(str(tmp_path / "a.ass")) == (False, 0, 0)

    def test_header_only(self, tmp_path):
        p = tmp_path / "a.ass"
        p.write_text(ASS_HEADER, encoding="utf-8")
        assert read_resume_point(str(p)) == (True, 0, 0)  # 从头识别但不重写头

    def test_entries_resume_at_max_end(self, tmp_path):
        p = tmp_path / "a.ass"
        p.write_text(
            build_ass([SubtitleEntry(5000, 8000, "乙", "b"), SubtitleEntry(1000, 4000, "甲", "a")]),
            encoding="utf-8",
        )
        assert read_resume_point(str(p)) == (True, 8000, 2)  # 最大结束时间，非文件顺序

    def test_corrupted_text_parses_as_empty(self, tmp_path):
        p = tmp_path / "a.ass"
        p.write_text("这不是 ASS 内容\n随便几行\n", encoding="utf-8")
        assert read_resume_point(str(p)) == (True, 0, 0)

    def test_format_mmss(self):
        assert format_mmss(0) == "00:00"
        assert format_mmss(8000) == "00:08"
        assert format_mmss(65_430) == "01:05"
        assert format_mmss(-5) == "00:00"


class TestCacheFile:
    """识别缓存（JSONL）读写：追加即落盘、损坏行容错、元数据匹配。"""

    def _meta(self):
        return {
            "video_path": "video.mp4",
            "audio_duration_ms": 10000,
            "model": "fun-asr-realtime-2026-02-28",
        }

    def _state(self, meta):
        return CacheState(
            exists=True,
            complete=False,
            ass_done=False,
            resume_end_ms=0,
            sentence_count=0,
            meta=meta,
        )

    def test_cache_path_for(self):
        assert cache_path_for("X.ass") == "X.ass.cache"

    def test_append_flushes_immediately(self, tmp_path):
        p = tmp_path / "a.ass.cache"
        writer = CacheWriter(str(p), meta=self._meta())
        writer.append_sentence(AsrSentence(0, 100, "x"))
        # 关闭前即可读到（每条追加后立即 flush，进程中断零丢失）
        assert len(p.read_text(encoding="utf-8").splitlines()) == 2  # meta + sentence
        writer.append_sentence(AsrSentence(200, 300, "y"))
        writer.mark_complete()
        writer.close()
        lines = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]
        assert [x["type"] for x in lines] == ["meta", "sentence", "sentence", "status"]
        assert lines[0]["video_path"] == "video.mp4"
        assert lines[-1]["value"] == "complete"
        writer.append_sentence(AsrSentence(1, 2, "z"))  # 关闭后追加：静默忽略
        assert len(p.read_text(encoding="utf-8").splitlines()) == 4

    def test_read_cache_state_variants(self, tmp_path):
        assert not read_cache_state(str(tmp_path / "none.cache")).exists
        # 仅 meta：partial 无句子
        p = tmp_path / "partial.cache"
        writer = CacheWriter(str(p), meta=self._meta())
        writer.close()
        state = read_cache_state(str(p))
        assert state.exists and not state.complete and state.sentence_count == 0
        # 完整：句子 + complete 行
        writer = CacheWriter(str(p), meta=self._meta(), write_meta=False)
        writer.append_sentence(AsrSentence(0, 100, "x"))
        writer.mark_complete()
        writer.close()
        state = read_cache_state(str(p))
        assert state.complete and state.sentence_count == 1 and state.resume_end_ms == 100

    def test_corrupted_line_skipped_with_warning(self, tmp_path, caplog):
        p = tmp_path / "a.ass.cache"
        good = json.dumps(
            {"type": "sentence", "begin_ms": 0, "end_ms": 100, "text": "x"},
            ensure_ascii=False,
        )
        p.write_text(good + "\n{broken\n" + good + "\n", encoding="utf-8")
        with caplog.at_level(logging.WARNING, logger="renpy_overlay.video.one_click_subtitle"):
            state = read_cache_state(str(p))
        assert state.sentence_count == 2  # 损坏行跳过，其余保留
        assert any("损坏行" in record.message for record in caplog.records)

    def test_load_cache_sentences_order_and_skip(self, tmp_path):
        p = tmp_path / "a.ass.cache"
        p.write_text(
            json.dumps({"type": "meta"}, ensure_ascii=False)
            + "\n"
            + json.dumps(
                {"type": "sentence", "begin_ms": 0, "end_ms": 100, "text": "a"},
                ensure_ascii=False,
            )
            + "\n{broken\n"
            + json.dumps(
                {"type": "sentence", "begin_ms": 200, "end_ms": 300, "text": "b"},
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        sentences = load_cache_sentences(str(p))
        assert [(s.begin_ms, s.end_ms, s.text) for s in sentences] == [
            (0, 100, "a"),
            (200, 300, "b"),
        ]

    def test_match_cache_meta(self):
        matched, reason, warnings = match_cache_meta(
            self._state(self._meta()), "video.mp4", 10000, "fun-asr-realtime-2026-02-28"
        )
        assert matched and not warnings and not reason

    def test_match_cache_meta_path_mismatch_warns_but_matches(self):
        moved = self._state({**self._meta(), "video_path": "other/dir/video.mp4"})
        matched, _, warnings = match_cache_meta(
            moved, "video.mp4", 10000, "fun-asr-realtime-2026-02-28"
        )
        assert matched and warnings  # 移动过文件：警告但继续续做

    def test_match_cache_meta_model_mismatch_warns_but_matches(self):
        moved = self._state({**self._meta(), "model": "qwen-audio-3.1-asr-flash-streaming"})
        matched, _, warnings = match_cache_meta(
            moved, "video.mp4", 10000, "fun-asr-realtime-2026-02-28"
        )
        assert matched and warnings  # 换模型：警告但继续续做

    def test_match_cache_meta_duration_mismatch(self):
        far = self._state({**self._meta(), "audio_duration_ms": 99999})
        matched, reason, _ = match_cache_meta(
            far, "video.mp4", 10000, "fun-asr-realtime-2026-02-28"
        )
        assert not matched and "音轨时长不一致" in reason

    def test_match_cache_meta_none_tolerated(self):
        assert match_cache_meta(self._state(None), "video.mp4", 10000, "m")[0]


# ---------------------------------------------------------------------------
# 批量翻译协议
# ---------------------------------------------------------------------------


class TestParseBatchReply:
    def test_protocol_hit(self):
        assert parse_batch_reply("1|你好世界\n2｜再见/回见\n", 2) == [
            ["你好世界"],
            ["再见", "回见"],
        ]

    def test_fullwidth_slash_split(self):
        assert parse_batch_reply("1|你好／世界", 1) == [["你好", "世界"]]

    def test_missing_number_rejected(self):
        assert parse_batch_reply("1|你好", 2) is None

    def test_duplicate_number_rejected(self):
        assert parse_batch_reply("1|你好\n1|再见", 2) is None

    def test_overflow_line_rejected(self):
        assert parse_batch_reply("1|" + "一" * 17, 1) is None

    def test_custom_width_accepts_wide_line(self):
        wide = "a" * 40
        assert parse_batch_reply(f"1|{wide}", 1, max_chars=40) == [[wide]]
        assert parse_batch_reply(f"1|{wide}", 1) is None  # 默认 16 仍拒绝

    def test_empty(self):
        assert parse_batch_reply("", 1) is None
        assert parse_batch_reply(None, 1) is None


class TestTranslateBatch:
    KW = dict(
        base_url="https://t.example",
        api_key="sk",
        model="tr",
        timeout=30.0,
        enable_thinking=False,
        reasoning_effort="none",
    )

    def test_protocol_hit_single_request(self):
        calls: list[tuple[str, str | None]] = []

        def fake_translate(text, **kwargs):
            calls.append((text, kwargs.get("system_prompt")))
            return "1|你好世界\n2|再见"

        result = translate_batch(["hello", "bye"], translate_fn=fake_translate, **self.KW)
        assert result == [["你好世界"], ["再见"]]
        assert len(calls) == 1  # 协议命中：仅一次请求
        assert calls[0][0] == "1. hello\n2. bye"  # 编号文本形态固定（回归基线）
        assert calls[0][1] == SUBTITLE_ZH_SYSTEM_PROMPT

    def test_fallback_per_sentence_on_bad_protocol(self):
        def fake_translate(text, **kwargs):
            if text.startswith("1. "):
                return "模型没有按协议输出"  # 无编号行 → 解析失败 → 逐句回退
            return {"hello": "你好世界", "bye": "再见"}[text]

        result = translate_batch(["hello", "bye"], translate_fn=fake_translate, **self.KW)
        assert result == [["你好世界"], ["再见"]]

    def test_fallback_on_request_error(self):
        def fake_translate(text, **kwargs):
            if "1. " in text:
                raise TranslationError("服务不可达")
            return {"hello": "你好", "bye": "再见"}[text]

        result = translate_batch(["hello", "bye"], translate_fn=fake_translate, **self.KW)
        assert result == [["你好"], ["再见"]]

    def test_custom_prompt_used_for_batch_and_fallback(self):
        prompts: list[str | None] = []

        def fake_translate(text, **kwargs):
            prompts.append(kwargs.get("system_prompt"))
            return "not a protocol reply" if text.startswith("1. ") else "hello"

        result = translate_batch(
            ["a", "b"],
            system_prompt="CUSTOM PROMPT",
            translate_fn=fake_translate,
            **self.KW,
        )
        assert result == [["hello"], ["hello"]]
        assert prompts == ["CUSTOM PROMPT"] * 3  # 批量 1 次 + 逐句回退 2 次同源

    def test_protocol_disabled_skips_batch_request(self):
        calls: list[str] = []

        def fake_translate(text, **kwargs):
            calls.append(text)
            return "hello"

        result = translate_batch(
            ["a", "b"], protocol_disabled=True, translate_fn=fake_translate, **self.KW
        )
        assert result == [["hello"], ["hello"]]
        assert calls == ["a", "b"]  # 未发起编号批量请求


class TestIterTranslateBatches:
    KW = dict(
        base_url="u",
        api_key="k",
        model="m",
        timeout=1.0,
        enable_thinking=False,
        reasoning_effort="none",
    )

    def test_batch_sizes_and_offsets(self):
        texts = [f"t{i}" for i in range(25)]
        groups = list(
            iter_translate_batches(
                texts, batch_size=10, translate_fn=_protocol_translate, **self.KW
            )
        )
        assert [offset for offset, _, _ in groups] == [0, 10, 20]
        assert [len(group) for _, group, _ in groups] == [10, 10, 5]
        assert groups[2][2] == [["t20"], ["t21"], ["t22"], ["t23"], ["t24"]]

    def test_protocol_failure_disables_batch_for_rest_of_run(self):
        calls: list[str] = []

        def fake_translate(text, **kwargs):
            calls.append(text)
            return "bad reply" if text.startswith("1. ") else "ok"

        groups = list(
            iter_translate_batches(
                [f"t{i}" for i in range(20)],
                batch_size=10,
                translate_fn=fake_translate,
                **self.KW,
            )
        )
        assert len(groups) == 2
        assert sum(1 for call in calls if call.startswith("1. ")) == 1  # 仅首组尝试批量

    def test_stops_after_first_batch_when_stopped(self):
        flag = {"stop": False}

        def fake_translate(text, **kwargs):
            flag["stop"] = True  # 第一批翻译后置位
            return _protocol_translate(text)

        texts = [f"t{i}" for i in range(20)]
        groups = list(
            iter_translate_batches(
                texts,
                batch_size=10,
                translate_fn=fake_translate,
                is_stopped=lambda: flag["stop"],
                **self.KW,
            )
        )
        assert len(groups) == 1


# ---------------------------------------------------------------------------
# ASS 兼容（「加载字幕」链路）
# ---------------------------------------------------------------------------


class TestAssCompatibility:
    def test_roundtrip_and_segment_mapping(self):
        entries = plan_subtitle_entries(
            [
                _plan(1000, 2600, ["你好世界"]),
                _plan(3000, 4600, ["再见", "回见"]),
            ]
        )
        text = build_ass(entries)
        assert text.startswith(ASS_HEADER)
        parsed = parse_ass(text)
        assert [(p.start_ms, p.end_ms, p.text_zh, p.text_src) for p in parsed] == [
            (e.start_ms, e.end_ms, e.text_zh, e.text_src) for e in entries
        ]
        assert entries_to_segments(parsed) == [
            ClipSegment(e.start_ms, e.end_ms, origin="subtitle") for e in entries
        ]


# ---------------------------------------------------------------------------
# 主流程（依赖注入）
# ---------------------------------------------------------------------------


class TestRunOneClick:
    def _run(
        self,
        tmp_path,
        *,
        extract=b"wav",
        sentences=None,
        stopped_asr=False,
        translate=None,
        is_stopped=None,
        stage=None,
        progress=None,
    ):
        sub = str(tmp_path / "video.ass")

        def collector(wav, **kwargs):
            return (list(sentences or []), stopped_asr)

        written = run_one_click(
            video_path="video.mp4",
            duration_ms=10000,
            subtitle_path=sub,
            config=_FakeConfig(),
            translate_fn=translate,
            asr_collector=collector,
            extract_fn=(lambda **kwargs: extract),
            stage=stage,
            progress=progress,
            is_stopped=is_stopped,
        )
        return sub, written

    def test_happy_path_writes_bilingual_ass(self, tmp_path):
        sentences = [AsrSentence(0, 2000, "hello world"), AsrSentence(3000, 5000, "goodbye")]
        stages: list[str] = []
        notes: list[tuple[int, int, str]] = []
        sub, written = self._run(
            tmp_path,
            sentences=sentences,
            translate=_protocol_translate,
            stage=stages.append,
            progress=lambda done, total, note: notes.append((done, total, note)),
        )
        assert written == 2
        assert any("识别完成" in line for line in stages)
        assert notes[-1] == (2, 2, "已写入 2 行")  # done/total 均为句子数，note 带行数
        text = Path(sub).read_text(encoding="utf-8")
        assert text.count("[Events]") == 1  # 头段一次
        entries = parse_ass(text)
        assert len(entries) == 2
        assert entries[0].text_zh == "hello world"
        assert entries[0].text_src == "hello world"  # 双语原文与中文对应

    def test_empty_recognition_raises_without_ass(self, tmp_path):
        sub = str(tmp_path / "video.ass")
        cache = cache_path_for(sub)
        with pytest.raises(RuntimeError, match="音频未识别到语音内容"):
            self._run(tmp_path, sentences=[])
        # 两阶段：识别阶段中断/空结果 → 只留缓存，不创建 ASS
        assert not Path(sub).exists()
        assert read_cache_state(cache).exists  # 缓存已建（仅元数据，无句子）

    def test_recognition_interrupt_keeps_cache_only(self, tmp_path):
        sub = str(tmp_path / "video.ass")
        cache = cache_path_for(sub)
        stages: list[str] = []
        sentences = [AsrSentence(0, 2000, "hello world"), AsrSentence(3000, 5000, "goodbye")]
        flag = {"stop": False}

        def collector(wav, on_sentence=None, **kwargs):
            for s in sentences[:1]:  # 只到达第一句即被停止
                if on_sentence:
                    on_sentence(s)
            flag["stop"] = True
            return (list(sentences[:1]), True)

        written = run_one_click(
            video_path="video.mp4",
            duration_ms=10000,
            subtitle_path=sub,
            config=_FakeConfig(),
            translate_fn=_protocol_translate,
            asr_collector=collector,
            extract_fn=(lambda **kwargs: b"wav"),
            stage=stages.append,
            is_stopped=lambda: flag["stop"],
        )
        assert written == 0
        assert not Path(sub).exists()  # 识别阶段中断：不创建 ASS
        state = read_cache_state(cache)
        assert state.exists and not state.complete  # 缓存 partial（无 complete 行）
        assert state.sentence_count == 1  # 已识别句全部留存
        assert any("缓存已保留 1 句" in line for line in stages)
        assert any("可从 00:02" in line for line in stages)  # 已留存句末尾为续做起点

    def _cache_meta(self):
        return {
            "video_path": "video.mp4",
            "audio_duration_ms": 10000,
            "model": "fun-asr-realtime-2026-02-28",
        }

    def test_cache_partial_resumes_recognition(self, tmp_path):
        sub = str(tmp_path / "video.ass")
        cache = cache_path_for(sub)
        writer = CacheWriter(cache, meta=self._cache_meta())
        writer.append_sentence(AsrSentence(1000, 4000, "old"))
        writer.close()  # partial：无 complete 行
        sentences = [
            AsrSentence(0, 3000, "dup"),  # 平移后 1000-4000：与缓存重叠 → 丢弃（不写缓存）
            AsrSentence(3000, 6000, "new"),  # 平移后 4000-7000：新句 → 追加
        ]
        extract_calls: list[dict] = []
        stages: list[str] = []

        def collector(wav, on_sentence=None, **kwargs):
            for s in sentences:
                if on_sentence:
                    on_sentence(s)
            return (list(sentences), False)

        written = run_one_click(
            video_path="video.mp4",
            duration_ms=10000,
            subtitle_path=sub,
            config=_FakeConfig(),
            translate_fn=_protocol_translate,
            asr_collector=collector,
            extract_fn=(lambda **kwargs: extract_calls.append(kwargs) or b"wav"),
            stage=stages.append,
        )
        assert written == 2  # 阶段二从缓存全集重放（old + new）
        assert extract_calls[0]["start_s"] == pytest.approx(1.0)  # 4000 - 回溯 3000
        lines = [
            json.loads(x) for x in Path(cache).read_text(encoding="utf-8").splitlines() if x.strip()
        ]
        assert [x["type"] for x in lines] == [
            "meta",
            "sentence",
            "sentence",
            "status",
            "status",
        ]
        assert lines[-2]["value"] == "complete"  # 识别完成
        assert lines[-1]["value"] == "ass_done"  # 字幕已从完整缓存生成
        assert [x["text"] for x in lines if x["type"] == "sentence"] == ["old", "new"]
        entries = parse_ass(Path(sub).read_text(encoding="utf-8"))
        assert [e.text_zh for e in entries] == ["old", "new"]
        assert any("续做起点 00:04" in line for line in stages)

    def test_cache_complete_skips_recognition_and_rebuilds_ass(self, tmp_path):
        sub = str(tmp_path / "video.ass")
        cache = cache_path_for(sub)
        writer = CacheWriter(cache, meta=self._cache_meta())
        writer.append_sentence(AsrSentence(0, 2000, "hello world"))
        writer.append_sentence(AsrSentence(3000, 5000, "goodbye"))
        writer.mark_complete()
        writer.close()
        calls = {"collect": 0}

        def collector(wav, on_sentence=None, **kwargs):
            calls["collect"] += 1
            return ([], False)

        stages: list[str] = []
        written = run_one_click(
            video_path="video.mp4",
            duration_ms=10000,
            subtitle_path=sub,
            config=_FakeConfig(),
            translate_fn=_protocol_translate,
            asr_collector=collector,
            extract_fn=(lambda **kwargs: b"wav"),
            stage=stages.append,
        )
        assert calls["collect"] == 0  # 缓存完整：跳过识别
        assert written == 2
        text = Path(sub).read_text(encoding="utf-8")
        assert text.count("[Events]") == 1  # 头段只写一次
        assert [e.text_zh for e in parse_ass(text)] == ["hello world", "goodbye"]
        assert any("跳过识别" in line for line in stages)
        state = read_cache_state(cache)
        assert state.ass_done  # 完整生成后标记 ass_done

    def test_cache_ass_done_returns_zero_when_ass_exists(self, tmp_path):
        sub = str(tmp_path / "video.ass")
        cache = cache_path_for(sub)
        writer = CacheWriter(cache, meta=self._cache_meta())
        writer.append_sentence(AsrSentence(0, 2000, "hello world"))
        writer.mark_complete()
        writer.close()
        append_cache_status(cache, "ass_done")
        _write_ass(sub, [SubtitleEntry(0, 2000, "hello world", "hello world")])
        stages: list[str] = []
        written = run_one_click(
            video_path="video.mp4",
            duration_ms=10000,
            subtitle_path=sub,
            config=_FakeConfig(),
            translate_fn=_protocol_translate,
            asr_collector=lambda wav, on_sentence=None, **kwargs: ([], False),
            extract_fn=(lambda **kwargs: b"wav"),
            stage=stages.append,
        )
        assert written == 0
        assert any("字幕已生成且识别缓存完整" in line for line in stages)
        assert len(parse_ass(Path(sub).read_text(encoding="utf-8"))) == 1  # 未被重写

    def test_cache_meta_mismatch_backs_up_and_restarts(self, tmp_path):
        sub = str(tmp_path / "video.ass")
        cache = cache_path_for(sub)
        writer = CacheWriter(cache, meta={**self._cache_meta(), "audio_duration_ms": 99999})
        writer.append_sentence(AsrSentence(0, 1000, "other"))
        writer.close()
        stages: list[str] = []
        extract_calls: list[dict] = []
        written = run_one_click(
            video_path="video.mp4",
            duration_ms=10000,
            subtitle_path=sub,
            config=_FakeConfig(),
            translate_fn=_protocol_translate,
            asr_collector=lambda wav, on_sentence=None, **kwargs: (
                [AsrSentence(0, 2000, "hello world")],
                False,
            ),
            extract_fn=(lambda **kwargs: extract_calls.append(kwargs) or b"wav"),
            stage=stages.append,
        )
        assert written == 1
        assert Path(cache + ".bak").exists()  # 旧缓存已备份（数据保全）
        assert extract_calls[0]["start_s"] == pytest.approx(0.0)  # 从头识别
        assert any("不一致" in line for line in stages)
        lines = [json.loads(x) for x in Path(cache).read_text(encoding="utf-8").splitlines()]
        assert lines[0]["audio_duration_ms"] == 10000  # 新缓存使用本轮元数据

    def test_extract_failure_raises_without_file(self, tmp_path):
        sub = str(tmp_path / "video.ass")
        with pytest.raises(RuntimeError, match="音频提取失败"):
            self._run(tmp_path, extract=None)
        assert not Path(sub).exists()  # 提取失败：尚未到建文件阶段

    def test_resume_from_existing_subtitle(self, tmp_path):
        sub = str(tmp_path / "video.ass")
        _write_ass(
            sub,
            [SubtitleEntry(1000, 4000, "甲", "a"), SubtitleEntry(5000, 8000, "乙", "b")],
        )
        sentences = [
            AsrSentence(0, 3000, "dup"),  # 平移后 5000-8000：与已有重叠 → 丢弃
            AsrSentence(3000, 6000, "new"),  # 平移后 8000-11000：新句 → 保留
        ]
        extract_calls: list[dict] = []
        stages: list[str] = []
        written = run_one_click(
            video_path="video.mp4",
            duration_ms=10000,
            subtitle_path=sub,
            config=_FakeConfig(),
            translate_fn=_protocol_translate,
            asr_collector=lambda wav, **kwargs: (list(sentences), False),
            extract_fn=(lambda **kwargs: extract_calls.append(kwargs) or b"wav"),
            stage=stages.append,
        )
        assert written == 1  # 重叠句被去重，只新增新句
        assert extract_calls[0]["start_s"] == pytest.approx(5.0)  # 8000 - 回溯 3000
        assert extract_calls[0]["end_s"] == pytest.approx(10.0)
        text = Path(sub).read_text(encoding="utf-8")
        assert text.count("[Events]") == 1  # 续做不重复写头
        entries = parse_ass(text)
        assert len(entries) == 3  # 2 条旧 + 1 条新
        assert entries[-1].text_zh == "new"
        assert (entries[-1].start_ms, entries[-1].end_ms) == (8000, 13000)
        assert any("续做起点 00:08" in line for line in stages)
        assert any("累计共 3 条" in line for line in stages)

    def test_resume_overlap_only_writes_nothing_new(self, tmp_path):
        sub = str(tmp_path / "video.ass")
        _write_ass(sub, [SubtitleEntry(1000, 4000, "甲", "a")])
        stages: list[str] = []
        written = run_one_click(
            video_path="video.mp4",
            duration_ms=10000,
            subtitle_path=sub,
            config=_FakeConfig(),
            translate_fn=_protocol_translate,
            asr_collector=lambda wav, **kwargs: ([AsrSentence(0, 3000, "dup")], False),
            extract_fn=(lambda **kwargs: b"wav"),
            stage=stages.append,
        )
        assert written == 0
        assert any("未产生新句" in line for line in stages)  # 回溯段与已有字幕重叠
        text = Path(sub).read_text(encoding="utf-8")
        assert len(parse_ass(text)) == 1  # 原有条目不动
        assert text.count("[Events]") == 1  # 不重复写头

    def test_resume_point_beyond_duration_raises(self, tmp_path):
        sub = str(tmp_path / "video.ass")
        _write_ass(sub, [SubtitleEntry(9000, 12000, "尾", "t")])
        with pytest.raises(RuntimeError, match="已不早于音频总时长"):
            run_one_click(
                video_path="video.mp4",
                duration_ms=10000,
                subtitle_path=sub,
                config=_FakeConfig(),
                translate_fn=_protocol_translate,
                asr_collector=lambda wav, **kwargs: ([], False),
                extract_fn=(lambda **kwargs: b"wav"),
            )
        assert len(parse_ass(Path(sub).read_text(encoding="utf-8"))) == 1  # 文件未被破坏

    def test_empty_existing_file_gets_header(self, tmp_path):
        sub = str(tmp_path / "video.ass")
        Path(sub).write_text("", encoding="utf-8")
        written = run_one_click(
            video_path="video.mp4",
            duration_ms=10000,
            subtitle_path=sub,
            config=_FakeConfig(),
            translate_fn=_protocol_translate,
            asr_collector=lambda wav, **kwargs: ([AsrSentence(0, 2000, "hello world")], False),
            extract_fn=(lambda **kwargs: b"wav"),
        )
        assert written == 1
        text = Path(sub).read_text(encoding="utf-8")
        assert text.startswith(ASS_HEADER)  # 空文件：补写头
        assert text.count("[Events]") == 1
        assert len(parse_ass(text)) == 1

    def test_translation_interrupt_keeps_written(self, tmp_path):
        sentences = [AsrSentence(i * 2000, i * 2000 + 1500, f"s{i}") for i in range(12)]
        flag = {"stop": False}

        def translate(text, **kwargs):
            flag["stop"] = True  # 第一批（10 句）翻译后置位
            return _protocol_translate(text)

        sub, written = self._run(
            tmp_path, sentences=sentences, translate=translate, is_stopped=lambda: flag["stop"]
        )
        assert written == 10  # 只有第一批落盘
        entries = parse_ass(Path(sub).read_text(encoding="utf-8"))
        assert len(entries) == 10

    def test_translation_failure_raises_with_written(self, tmp_path):
        sentences = [AsrSentence(i * 2000, i * 2000 + 1500, f"s{i}") for i in range(12)]
        calls = {"n": 0}

        def translate(text, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return _protocol_translate(text)
            raise TranslationError("服务端错误")

        sub = str(tmp_path / "video.ass")
        with pytest.raises(OneClickSubtitleError) as excinfo:
            run_one_click(
                video_path="video.mp4",
                duration_ms=30000,
                subtitle_path=sub,
                config=_FakeConfig(),
                translate_fn=translate,
                asr_collector=lambda wav, **kwargs: (list(sentences), False),
                extract_fn=(lambda **kwargs: b"wav"),
            )
        assert excinfo.value.written == 10
        # 已落盘内容保留（flush 生效）
        assert len(parse_ass(Path(sub).read_text(encoding="utf-8"))) == 10
