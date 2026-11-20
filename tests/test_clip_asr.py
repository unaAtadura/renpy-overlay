"""剪辑窗口「语音识别」按钮的离线验证：切片定位/按钮态/时长换算与 worker。

遵循项目离线测试约定：不实例化真实窗口 —— 切片定位、按钮可用态、时长
换算均为模块级纯函数；worker 直接同步调用 ``run()`` 并 monkeypatch 音轨/
网络函数，不触真实媒体与 API；窗口落库方法用 ``__new__`` + 鸭子 stub 验证
（SQLite 连接只在主线程使用的约定不变）。
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QCoreApplication

from renpy_overlay.translator import TranslationError
from renpy_overlay.video.asr_store import open_store
from renpy_overlay.video.av_media import ExtractedAudio
from renpy_overlay.video.clip import clip_asr as module
from renpy_overlay.video.clip.clip_asr import (
    ClipAsrResult,
    ClipAsrWorker,
    clip_asr_button_enabled,
    segment_at_position,
    segment_duration_s,
)
from renpy_overlay.video.clip.editing.interfaces import ClipSegment
from renpy_overlay.video.clip.editor_window import EditorWindow


@pytest.fixture(scope="module", autouse=True)
def _qt_core_app():
    """QThread / 信号需要 Qt 应用实例（无显示环境用 QCoreApplication）。"""
    app = QCoreApplication.instance()
    if app is None:
        app = QCoreApplication([])
    yield app


class _Config:
    """识别+翻译所需最小配置（ASR 三键 + 翻译主链 + 提示词）。"""

    api_base_url_asr = ""
    model_asr = "asr-model"
    api_key_asr = ""
    api_base_url = "https://translate.example"
    model = "translator"
    api_key = "sk-tr"
    api_timeout = 5.0
    enable_thinking = False
    reasoning_effort = "none"
    system_prompt = "CUSTOM SYSTEM PROMPT"


# ---------------------------------------------------------------- 纯函数


def test_segment_at_position_left_closed_right_open():
    segments = [ClipSegment(1000, 2000), ClipSegment(2000, 3000)]
    assert segment_at_position([], 1500) is None
    assert segment_at_position(segments, 999) is None
    assert segment_at_position(segments, 1000) is segments[0]  # 起点包含
    assert segment_at_position(segments, 1500) is segments[0]
    assert segment_at_position(segments, 2000) is segments[1]  # 终点归下一片
    assert segment_at_position(segments, 2999) is segments[1]
    assert segment_at_position(segments, 3000) is None  # 最后一片终点不包含


def test_segment_at_position_skips_gaps():
    segments = [ClipSegment(0, 500), ClipSegment(800, 1200)]
    assert segment_at_position(segments, 499) is segments[0]
    assert segment_at_position(segments, 501) is None  # 间隙
    assert segment_at_position(segments, 799) is None
    assert segment_at_position(segments, 800) is segments[1]


def test_clip_asr_button_enabled():
    assert clip_asr_button_enabled([]) is False  # 无切片标记置灰
    assert clip_asr_button_enabled([ClipSegment(0, 1000)]) is True
    assert clip_asr_button_enabled([ClipSegment(0, 1000)], busy=True) is False


def test_segment_duration_s_rounding_and_floor():
    assert segment_duration_s(0, 0) == 1  # 0 秒记录无意义：最少 1 秒
    assert segment_duration_s(0, 400) == 1  # 四舍五入后 0 → 钳到 1
    assert segment_duration_s(0, 1400) == 1
    assert segment_duration_s(0, 1500) == 2
    assert segment_duration_s(0, 2600) == 3
    assert segment_duration_s(2000, 1000) == 1  # 逆序钳零后仍至少 1 秒


# ---------------------------------------------------------------- worker


def _collect(worker):
    """连接 worker 信号到列表，返回 (progress, ok, failed) 收集器与计数。"""
    progress: list[str] = []
    ok: list[object] = []
    failed: list[str] = []
    worker.progress.connect(progress.append)
    worker.finished_ok.connect(ok.append)
    worker.failed.connect(failed.append)
    return progress, ok, failed


def test_worker_runs_asr_translate_and_reports_result(monkeypatch):
    calls: dict[str, object] = {}
    acquire: list[int] = []
    release: list[int] = []

    def fake_extract(**kwargs):
        calls["extract"] = kwargs
        return ExtractedAudio(
            asr_wav=b"wav-bytes",
            archive_wav=b"archive-wav",
            sample_rate=48_000,
            channels=2,
        )

    def fake_recognize(wav, **kwargs):
        calls["recognize_wav"] = wav
        calls["recognize_kwargs"] = kwargs
        return "hello"

    def fake_translate(text, **kwargs):
        calls["translate_text"] = text
        calls["translate_kwargs"] = kwargs
        return "你好"

    monkeypatch.setattr(module, "extract_audio", fake_extract)
    monkeypatch.setattr(module, "recognize_audio", fake_recognize)
    monkeypatch.setattr(module, "translate_text", fake_translate)

    worker = ClipAsrWorker(
        ClipSegment(1000, 3500),
        "v.mp4",
        _Config(),
        api_acquire=lambda: acquire.append(1),
        api_release=lambda: release.append(1),
    )
    progress, ok, failed = _collect(worker)
    worker.run()

    assert failed == []
    assert acquire == [1] and release == [1], "必须占用并释放 API 互斥槽"
    assert calls["extract"] == {
        "video_path": "v.mp4",
        "start_s": 1.0,
        "end_s": 3.5,
        "include_archive": True,
    }
    assert calls["recognize_wav"] == b"wav-bytes"
    assert calls["recognize_kwargs"]["model"] == "asr-model"
    assert calls["translate_text"] == "hello"
    assert calls["translate_kwargs"]["model"] == "translator"
    assert calls["translate_kwargs"]["system_prompt"] == "CUSTOM SYSTEM PROMPT"
    assert len(ok) == 1
    result = ok[0]
    assert isinstance(result, ClipAsrResult)
    assert (result.start_ms, result.end_ms) == (1000, 3500)
    assert (result.archive_wav, result.text, result.translation) == (
        b"archive-wav",
        "hello",
        "你好",
    )
    assert (result.archive_sample_rate, result.archive_channels) == (48_000, 2)
    assert result.archive_sample_format == "pcm_f32le"
    assert result.duration_s == 3  # 2500ms 四舍五入
    assert progress and "ASR" in progress[1], "进度应覆盖截取→识别→翻译阶段"


def test_worker_collapses_translation_error(monkeypatch):
    release: list[int] = []
    monkeypatch.setattr(
        module,
        "extract_audio",
        lambda **kwargs: ExtractedAudio(b"wav", b"archive", 16_000, 1),
    )
    monkeypatch.setattr(module, "recognize_audio", lambda wav, **kwargs: "hello")

    def boom(text, **kwargs):
        raise TranslationError("服务不可用")

    monkeypatch.setattr(module, "translate_text", boom)
    worker = ClipAsrWorker(
        ClipSegment(0, 1000),
        "v.mp4",
        _Config(),
        api_release=lambda: release.append(1),
    )
    _progress, ok, failed = _collect(worker)
    worker.run()
    assert ok == []
    assert failed == ["服务不可用"]
    assert release == [1], "失败也必须释放 API 互斥槽"


def test_worker_fails_when_extract_returns_none(monkeypatch):
    monkeypatch.setattr(module, "extract_audio", lambda **kwargs: None)
    worker = ClipAsrWorker(ClipSegment(0, 1000), "v.mp4", _Config())
    _progress, ok, failed = _collect(worker)
    worker.run()
    assert ok == []
    assert failed and "音频截取失败" in failed[0]


def test_worker_stop_before_asr_skips_network(monkeypatch):
    called: list[int] = []
    monkeypatch.setattr(
        module,
        "extract_audio",
        lambda **kwargs: ExtractedAudio(b"wav", b"archive", 16_000, 1),
    )
    monkeypatch.setattr(module, "recognize_audio", lambda *a, **k: called.append(1) or "x")
    worker = ClipAsrWorker(ClipSegment(0, 1000), "v.mp4", _Config())
    progress, ok, failed = _collect(worker)
    worker.stop()
    worker.run()
    assert called == [], "停止后不应发起 ASR 请求"
    assert ok == [] and failed == []
    assert any("已停止" in line for line in progress)


# ---------------------------------------------------------------- 窗口落库（主线程）


class _StubLogPanel:
    def __init__(self) -> None:
        self.lines: list[tuple[str, str]] = []

    def append_success(self, text: str, category: str = "") -> None:
        self.lines.append(("success", text))

    def append_warning(self, text: str, category: str = "") -> None:
        self.lines.append(("warning", text))

    def append_error(self, text: str, category: str = "") -> None:
        self.lines.append(("error", text))


def _make_host(store):
    host = EditorWindow.__new__(EditorWindow)
    host._asr_store = store
    host._log_panel = _StubLogPanel()
    return host


def test_on_clip_asr_ok_writes_asr_db(tmp_path):
    store = open_store(tmp_path)
    host = _make_host(store)
    result = ClipAsrResult(0, 2000, b"archive-wav", "你好", "Hello", 2, 48_000, 2, "pcm_f32le")
    EditorWindow._on_clip_asr_ok(host, result)
    assert store.entries() == [(1, 2, "你好", "Hello")]
    assert store.audio(1) == b"archive-wav", "落库应为归档音频而非 ASR 规格"
    assert any("pcm_f32le" in text for _kind, text in host._log_panel.lines)
    store.close()


def test_on_clip_asr_ok_without_archive_skips_db(tmp_path):
    """归档音频生成失败：仍完成识别/翻译，但不写库。"""
    store = open_store(tmp_path)
    host = _make_host(store)
    result = ClipAsrResult(0, 1000, None, "你好", "Hello", 1)
    EditorWindow._on_clip_asr_ok(host, result)
    assert store.count() == 0, "无归档音频时不得写入 ASR 规格音频"
    warnings = [text for kind, text in host._log_panel.lines if kind == "warning"]
    assert warnings and "归档音频不可用" in warnings[0]
    store.close()


def test_on_clip_asr_ok_without_store_logs_warning(tmp_path):
    host = _make_host(None)
    EditorWindow._on_clip_asr_ok(host, ClipAsrResult(0, 1000, b"archive-wav", "你好", "Hello", 1))
    kinds = [kind for kind, _text in host._log_panel.lines]
    assert "warning" in kinds, "asr.db 不可用时应提示未入库"


# ---------------------------------------------------------------- 入口配置预检


class _StreamingConfig(_Config):
    """回归配置：model_asr 误填实时 WebSocket 专用流式模型。"""

    model_asr = "qwen-audio-3.0-asr-flash-streaming"


def test_clip_entry_aborts_on_streaming_model_before_worker(tmp_path):
    """剪辑「语音识别」入口：流式模型误配时日志给出可操作提示且不建 worker。"""
    host = SimpleNamespace(
        _clip_asr_busy=False,
        _config=_StreamingConfig(),
        _markers=SimpleNamespace(segments=lambda: [ClipSegment(0, 1000)]),
        _player=SimpleNamespace(position=lambda: 500),
        _pane=SimpleNamespace(current_video_path=lambda: str(tmp_path / "v.mp4")),
        _log_panel=_StubLogPanel(),
    )
    EditorWindow._recognize_clip(host)
    assert not hasattr(host, "_clip_asr_worker"), "预检失败不得启动后台任务"
    warnings = [text for kind, text in host._log_panel.lines if kind == "warning"]
    assert warnings and "qwen3-asr-flash" in warnings[0]


def test_subtitle_entry_aborts_on_streaming_model_before_confirm(tmp_path):
    """「制作字幕」共用 HTTP ASR：同一预检生效，不弹确认、不删旧字幕。"""
    video = tmp_path / "v.mp4"
    video.write_bytes(b"video")
    old_subtitle = tmp_path / "v.ass"
    old_subtitle.write_text("old", encoding="utf-8")
    host = SimpleNamespace(
        _config=_StreamingConfig(),
        _markers=SimpleNamespace(segments=lambda: [ClipSegment(0, 1000)]),
        _pane=SimpleNamespace(current_video_path=lambda: str(video)),
        _log_panel=_StubLogPanel(),
    )
    EditorWindow._make_subtitles(host)
    assert old_subtitle.read_text(encoding="utf-8") == "old", "预检失败不得删除旧字幕"
    warnings = [text for kind, text in host._log_panel.lines if kind == "warning"]
    assert warnings and "qwen3-asr-flash" in warnings[0]
