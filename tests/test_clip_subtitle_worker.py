"""制作字幕 worker 的配置传导验证（offscreen；不触 ASR/网络/媒体链路）。

回归点：``_SubtitleWorker`` 必须把宿主 ``config.system_prompt`` 传入
``translate_text``——此前漏传会回落内置默认提示词，导致用户配置的
目标语言在「制作字幕」链路不生效。
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication

from renpy_overlay.video.clip import editor_window as module
from renpy_overlay.video.clip.editing.interfaces import ClipSegment


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class _Config:
    """制作字幕所需最小配置（ASR 三键 + 翻译主链 + 提示词）。"""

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


def test_editor_window_update_config_replaces_snapshot():
    """热重载后窗口持有新配置引用：下一次「制作字幕」取到新 system_prompt。"""

    class _Host:
        _config = "old-config"

    host = _Host()
    new_config = object()
    module.EditorWindow.update_config(host, new_config)
    assert host._config is new_config


def test_subtitle_worker_passes_configured_system_prompt(qapp, tmp_path, monkeypatch):
    calls: dict[str, object] = {}
    monkeypatch.setattr(module, "extract_wav", lambda **kwargs: b"wav")
    monkeypatch.setattr(module, "recognize_audio", lambda wav, **kwargs: "hello")

    def fake_translate(text, **kwargs):
        calls["text"] = text
        calls["system_prompt"] = kwargs.get("system_prompt")
        return "你好"

    monkeypatch.setattr(module, "translate_text", fake_translate)
    subtitle = tmp_path / "v.ass"
    worker = module._SubtitleWorker(
        [ClipSegment(0, 1000)],
        "v.mp4",
        str(subtitle),
        config=_Config(),
    )
    worker.run()

    assert calls["text"] == "hello"
    assert calls["system_prompt"] == "CUSTOM SYSTEM PROMPT"
    assert "Dialogue:" in subtitle.read_text(encoding="utf-8")
