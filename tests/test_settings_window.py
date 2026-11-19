"""设置窗口的离线验证：元数据完整性、键冲突优先级、值转换与合并写盘。

GUI 构造本身不在此覆盖（离线测试约定：不构造真实窗口），聚焦纯函数层
（栏目表 / SettingSpec / 值转换）与 ``config.update_config_keys`` 合并写盘
行为——这两块承载了需求的全部关键语义。
"""

from __future__ import annotations

import json

from renpy_overlay import config
from renpy_overlay.settings_window import (
    KIND_BOOL,
    KIND_COLOR,
    KIND_ENUM,
    KIND_FLOAT,
    KIND_INT,
    KIND_LANGS,
    KIND_STR,
    KIND_TEXT,
    SettingSpec,
    commit_value,
    format_langs,
    hidden_spec_keys,
    parse_langs,
    raw_value_for,
    section_names,
    spec_by_key,
    specs_for_section,
    visible_spec_keys,
)

# ------------------------------------------------------------------ 元数据完整性


def test_sections_cover_expected_names():
    """栏目划分覆盖计划给定的功能域（名称与顺序）。"""
    assert section_names() == [
        "翻译",
        "预构建翻译缓存",
        "视觉/识图",
        "语音识别（ASR）",
        "实时语音识别",
        "截图翻译与快捷键",
        "遥控截图",
        "听歌识曲",
        "视频录制与剪辑",
        "流式窗口样式",
        "AI 对话窗",
    ]


def test_every_spec_key_is_unique_within_section():
    """同一栏目内键不重复（同键复现只允许跨栏目）。"""
    for name in section_names():
        keys = [spec.key for spec in specs_for_section(name)]
        assert len(keys) == len(set(keys)), f"栏目 {name} 内存在重复键"


def test_same_key_across_sections_shares_one_spec():
    """API 主链路键在翻译与预构建栏目复现且为同一 spec 实例（共用一份配置）。"""
    for key in ("api_base_url", "api_timeout", "model", "api_key"):
        in_translation = spec_by_key_in(key, "翻译")
        in_prebuild = spec_by_key_in(key, "预构建翻译缓存")
        assert in_translation is not None and in_prebuild is not None
        assert in_translation is in_prebuild, "跨栏目同键应为同一 SettingSpec 实例"


def spec_by_key_in(key: str, section: str) -> SettingSpec | None:
    for spec in specs_for_section(section):
        if spec.key == key:
            return spec
    return None


def test_config_fields_covered_or_hidden():
    """AppConfig 的全部 JSON 键要么在界面展示、要么在 hidden 集合（无遗漏）。

    以「默认写盘的键集合」为基准（config._write_defaults 的输出键），
    这是配置面的事实清单。
    """
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "config.json"
        config.load_config(target)  # 触发默认写盘
        written = set(json.loads(target.read_text(encoding="utf-8")))
    visible = visible_spec_keys()
    hidden = hidden_spec_keys()
    assert written - visible - hidden == set(), (
        f"未收录进设置窗口的键：{written - visible - hidden}"
    )
    assert visible | hidden <= written, f"设置窗口引用了不存在的键：{visible | hidden - written}"


def test_last_game_dir_is_hidden_maintenance_key():
    assert "last_game_dir" in hidden_spec_keys()
    assert "last_game_dir" not in visible_spec_keys()


def test_restart_hints_removed():
    """需重启提示体系已移除（需求 future_自动重启.txt：确认后统一处理）。

    SettingSpec 不再有 restart 字段；全部 note 不含「需重启」字样（界面
    「（需重启）」后缀由 _SectionStack 直用 spec.label 一并消失，重启
    问询改由「确定」后的二次确认弹窗统一承担）。
    """
    import dataclasses

    field_names = {f.name for f in dataclasses.fields(SettingSpec)}
    assert "restart" not in field_names
    for name in section_names():
        for spec in specs_for_section(name):
            assert "需重启" not in spec.note, f"{spec.key} 的 note 仍含需重启字样"


def test_spin_ranges_match_config_validation():
    """数值控件范围与 config 校验范围一致（设置合法值启动时必过校验）。"""
    checks = {
        ("max_concurrency", 1, config.MAX_CONCURRENCY_LIMIT),
        ("retries", 0, config.MAX_RETRIES_LIMIT),
        ("circuit_break_threshold", 1, 100),
        ("screenshot_compress_percent", 1, 100),
        ("recording_duration", config.MIN_RECORDING_DURATION, 60),
    }
    for key, minimum, maximum in checks:
        spec = spec_by_key(key)
        assert spec is not None and spec.minimum == minimum and spec.maximum == maximum


def test_enum_specs_have_choices():
    fullscreen = spec_by_key("fullscreen_mode")
    assert fullscreen is not None
    assert fullscreen.kind == KIND_ENUM
    assert fullscreen.choices == ("sdl", "qt")
    style = spec_by_key("translate_window_style")
    assert style is not None
    assert style.choices == ("1", "2")


def test_body_fill_color_spec_registered_in_stream_style_section():
    """颜色配置项登记在「流式窗口样式」栏：取色控件 + 默认同源 config 常量。"""
    spec = spec_by_key("body_fill_color")
    assert spec is not None
    assert spec.kind == KIND_COLOR
    assert spec.default == config.DEFAULT_BODY_FILL_COLOR
    keys = {s.key for s in specs_for_section("流式窗口样式")}
    assert "body_fill_color" in keys


def test_prompt_specs_registered_in_expected_sections():
    """截图/字幕提示词与辅助键：栏目归属、控件类型、默认值与 config 同源。"""
    vision_keys = {spec.key for spec in specs_for_section("视觉/识图")}
    assert {
        "screenshot_prompt",
        "screenshot_retry_prompt",
        "screenshot_verify_translation",
    } <= vision_keys
    video_keys = {spec.key for spec in specs_for_section("视频录制与剪辑")}
    assert {"subtitle_system_prompt", "subtitle_max_line_chars"} <= video_keys

    assert spec_by_key("screenshot_prompt").kind == KIND_TEXT
    assert spec_by_key("screenshot_prompt").default == config.DEFAULT_SCREENSHOT_PROMPT
    assert spec_by_key("screenshot_retry_prompt").default == config.DEFAULT_SCREENSHOT_RETRY_PROMPT
    assert spec_by_key("screenshot_verify_translation").kind == KIND_BOOL
    assert spec_by_key("screenshot_verify_translation").default is True
    assert spec_by_key("subtitle_system_prompt").default == config.DEFAULT_SUBTITLE_SYSTEM_PROMPT
    max_spec = spec_by_key("subtitle_max_line_chars")
    assert max_spec.kind == KIND_INT
    assert (max_spec.minimum, max_spec.maximum) == (
        config.MIN_SUBTITLE_MAX_LINE_CHARS,
        config.MAX_SUBTITLE_MAX_LINE_CHARS,
    )
    assert max_spec.default == config.DEFAULT_SUBTITLE_MAX_LINE_CHARS


def test_prebuild_section_has_concurrency_and_scan_keys():
    keys = {spec.key for spec in specs_for_section("预构建翻译缓存")}
    assert {
        "max_concurrency",
        "initial_concurrency",
        "concurrency_increase_after",
        "latency_guard_seconds",
        "circuit_break_threshold",
        "retries",
        "include_tl_strings",
        "tl_langs",
    } <= keys


def test_hotkey_window_keys_are_individual_specs():
    """12 个窗口热键是 12 个独立键（各自读写 config.json 对应键）。"""
    keys = {spec.key for spec in specs_for_section("截图翻译与快捷键")}
    assert {f"hotkey_window_{i}" for i in range(1, 13)} <= keys
    window_4 = spec_by_key("hotkey_window_4")
    assert window_4 is not None and window_4.default == "4"
    window_9 = spec_by_key("hotkey_window_9")
    assert window_9 is not None and window_9.default == ""  # 9-12 默认未绑定
    assert "未绑定" in window_9.note  # 说明留空语义


# ------------------------------------------------------------------ 值转换


def test_parse_and_format_langs_roundtrip():
    assert parse_langs("chinese, japanese , ,korean") == ["chinese", "japanese", "korean"]
    assert parse_langs("") == []
    langs = ["zh", "ja"]
    assert parse_langs(format_langs(langs)) == langs


def test_commit_value_by_kind():
    spec_int = SettingSpec("k", "名", KIND_INT, 8, minimum=1, maximum=64)
    assert commit_value(spec_int, 7.0) == 7
    spec_float = SettingSpec("k", "名", KIND_FLOAT, 15.0, minimum=1.0, maximum=600.0)
    assert commit_value(spec_float, 20) == 20.0
    spec_langs = SettingSpec("k", "名", KIND_LANGS, ())
    assert commit_value(spec_langs, "zh, ja") == ["zh", "ja"]
    spec_bool = SettingSpec("k", "名", KIND_BOOL, False)
    assert commit_value(spec_bool, True) is True
    spec_str = SettingSpec("k", "名", KIND_STR, "")
    assert commit_value(spec_str, " alt+t ") == " alt+t "  # 快捷键交由 load 校验


def test_raw_value_for_falls_back_on_type_mismatch():
    spec = SettingSpec("k", "名", KIND_INT, 8, minimum=1, maximum=64)
    assert raw_value_for(spec, {"k": 16}) == 16
    assert raw_value_for(spec, {}) == 8  # 缺键回退默认
    assert raw_value_for(spec, {"k": "big"}) == 8  # 类型不符
    assert raw_value_for(spec, {"k": True}) == 8  # bool 不算数字
    assert raw_value_for(spec, {"k": 999}) == 8  # 越界回退
    assert raw_value_for(spec, {"k": 2.0}) == 2.0  # 整值浮点接受（写盘时收敛）


def test_raw_value_for_enum_invalid_falls_back():
    spec = SettingSpec("k", "名", KIND_ENUM, "sdl", choices=("sdl", "qt"))
    assert raw_value_for(spec, {"k": "qt"}) == "qt"
    assert raw_value_for(spec, {"k": "vulkan"}) == "sdl"


def test_raw_value_for_color_falls_back_on_invalid():
    """颜色键刷新走 config._read_color 同一校验（缺键/非法均回退默认）。"""
    spec = SettingSpec("k", "名", KIND_COLOR, "#FFFFFF")
    assert raw_value_for(spec, {"k": "#FF8000"}) == "#FF8000"
    assert raw_value_for(spec, {}) == "#FFFFFF"
    assert raw_value_for(spec, {"k": "red"}) == "#FFFFFF"
    assert raw_value_for(spec, {"k": 16711680}) == "#FFFFFF"


def test_commit_value_color_normalizes_uppercase():
    """写盘值规范化为 #RRGGBB 大写；非法输入回退 spec 默认（与控件无非法输出）。"""
    spec = SettingSpec("k", "名", KIND_COLOR, "#FFFFFF")
    assert commit_value(spec, "#ff8000") == "#FF8000"
    assert commit_value(spec, "#abc") == "#AABBCC"
    assert commit_value(spec, "red") == "#FFFFFF"


# ------------------------------------------------------------------ 合并写盘


def test_update_config_keys_merges_without_losing_others(tmp_path):
    """合并写盘：只改目标键，未展示键与手工编辑内容原样保留。"""
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps({"api_key": "sk-user", "custom_manual_key": 123, "max_concurrency": 2}),
        encoding="utf-8",
    )
    spec = spec_by_key("max_concurrency")
    assert spec is not None
    assert config.update_config_keys({spec.key: commit_value(spec, 16)}, path=target)
    written = json.loads(target.read_text(encoding="utf-8"))
    assert written["max_concurrency"] == 16
    assert written["api_key"] == "sk-user", "未展示键不得丢失"
    assert written["custom_manual_key"] == 123, "手工编辑的未知键不得丢失"


def test_update_config_keys_creates_file_when_missing(tmp_path):
    target = tmp_path / "sub" / "config.json"
    assert config.update_config_keys({"last_game_dir": "D:/G"}, path=target)
    assert json.loads(target.read_text(encoding="utf-8")) == {"last_game_dir": "D:/G"}


def test_update_config_keys_survives_broken_file(tmp_path):
    """坏文件不崩溃：合并写入以空骨架重建（仅含 updates）。"""
    target = tmp_path / "config.json"
    target.write_text("{ broken", encoding="utf-8")
    assert config.update_config_keys({"retries": 1}, path=target)
    assert json.loads(target.read_text(encoding="utf-8")) == {"retries": 1}


def test_written_values_pass_load_config_validation(tmp_path):
    """设置窗口写入的合法值经 load_config 严格校验后语义一致（闭环）。"""
    target = tmp_path / "config.json"
    updates: dict = {}
    for spec_key, widget_value in (
        ("max_concurrency", 16),
        ("retries", 3),
        ("include_tl_strings", False),
        ("tl_langs", "zh, ja"),
        ("api_timeout", 45.0),
        ("recording_duration", 10),
        ("body_fill_color", "#ff8000"),
    ):
        spec = spec_by_key(spec_key)
        assert spec is not None
        updates[spec_key] = commit_value(spec, widget_value)
    assert config.update_config_keys(updates, path=target)
    loaded = config.load_config(target)
    assert loaded.max_concurrency == 16
    assert loaded.retries == 3
    assert loaded.include_tl_strings is False
    assert loaded.tl_langs == ("zh", "ja")
    assert loaded.api_timeout == 45.0
    assert loaded.recording_duration == 10
    assert loaded.body_fill_color == "#FF8000"  # 规范化后通过严格校验（闭环）


# ------------------------------------------------------------------ 键冲突优先级


def test_existing_user_values_not_overwritten_by_defaults(tmp_path):
    """键冲突优先级（需求）：本项目已有键的用户取值不被窗口默认覆盖。"""
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps({"api_base_url": "https://user.example", "api_timeout": 45.0}),
        encoding="utf-8",
    )
    raw = json.loads(target.read_text(encoding="utf-8"))
    # 模拟窗口刷新读取：用户取值原样显示（raw_value_for 不落默认）
    spec = spec_by_key("api_base_url")
    assert spec is not None
    assert raw_value_for(spec, raw) == "https://user.example"


# ------------------------------------------------------------------ 确认与重启（offscreen 驱动三分支）

_QAPP = None  # 模块级持有 QApplication 引用（局部变量会被 GC 销毁 → QWidget 构造 abort）


def _ensure_qapp():
    global _QAPP
    if _QAPP is None:
        from PyQt6.QtWidgets import QApplication

        _QAPP = QApplication.instance() or QApplication([])
    return _QAPP


class _CallableStub:
    """可编程替身：记录调用次数并返回预置值 / 抛出预置异常。"""

    def __init__(self, result=None, exc: Exception | None = None) -> None:
        self.calls = 0
        self.result = result
        self.exc = exc

    def __call__(self):
        self.calls += 1
        if self.exc is not None:
            raise self.exc
        return self.result


def _make_window(on_reload, on_restart=None):
    """offscreen 构造设置窗口（on_reload / on_restart 全替身，不触宿主）。"""
    from renpy_overlay.settings_window import SettingsWindow

    _ensure_qapp()
    return SettingsWindow(on_reload=on_reload, on_restart=on_restart)


def _answer_stub(answers: list[str]):
    """问答替身：按预置序列逐个返回三态选择（不弹真实对话框）。"""

    seq = iter(answers)
    asked: list[str] = []

    def impl() -> str:
        choice = next(seq)
        asked.append(choice)
        return choice

    impl.asked = asked  # type: ignore[attr-defined]
    return impl


def test_reload_failure_skips_restart_dialog():
    """重载失败：不弹重启问询、不触发重启（保持现状失败提示）。"""
    reload_stub = _CallableStub(result="读取配置失败：x")
    window = _make_window(on_reload=reload_stub)
    window._ask_restart_impl = _answer_stub(["restart"])
    restart_stub = _CallableStub()
    window._on_restart = restart_stub
    window._on_reload_clicked()
    assert reload_stub.calls == 1
    assert window._ask_restart_impl.asked == []  # 未问询
    assert restart_stub.calls == 0


def test_confirm_restart_branch_invokes_host():
    """问询返回 restart：调宿主重启回调（成功无额外提示动作）。"""
    window = _make_window(on_reload=_CallableStub(result=None))
    window._ask_restart_impl = _answer_stub(["restart"])
    restart_stub = _CallableStub(result=None)
    window._on_restart = restart_stub
    window._on_reload_clicked()
    assert window._ask_restart_impl.asked == ["restart"]
    assert restart_stub.calls == 1


def test_confirm_restart_failure_hints_and_keeps_window():
    """重启回调失败：hint 明确提示且窗口保留（不 close）。"""
    window = _make_window(on_reload=_CallableStub(result=None))
    window._ask_restart_impl = _answer_stub(["restart"])
    window._on_restart = _CallableStub(result="启动新实例失败，详见日志")
    closed: list[int] = []
    window.close = lambda: closed.append(1)  # 记录替身：验证未关窗
    window._on_reload_clicked()
    assert "重启失败" in window._hint_label.text()
    assert closed == []


def test_confirm_close_branch_closes_settings_window():
    """问询返回 close：关闭设置窗口（效果同关闭按钮），不触发重启。"""
    window = _make_window(on_reload=_CallableStub(result=None))
    window._ask_restart_impl = _answer_stub(["close"])
    restart_stub = _CallableStub()
    window._on_restart = restart_stub
    closed: list[int] = []
    window.close = lambda: closed.append(1)
    window._on_reload_clicked()
    assert closed == [1]
    assert restart_stub.calls == 0


def test_confirm_cancel_branch_keeps_everything():
    """问询返回 cancel：仅关弹窗返回设置窗口，不重启不关窗。"""
    window = _make_window(on_reload=_CallableStub(result=None))
    window._ask_restart_impl = _answer_stub(["cancel"])
    restart_stub = _CallableStub()
    window._on_restart = restart_stub
    closed: list[int] = []
    window.close = lambda: closed.append(1)
    window._on_reload_clicked()
    assert restart_stub.calls == 0
    assert closed == []


def test_restart_without_host_callback_hints_unavailable():
    """未接入宿主重启回调：点「重启」提示不可用，不崩溃不关窗。"""
    window = _make_window(on_reload=_CallableStub(result=None), on_restart=None)
    window._ask_restart_impl = _answer_stub(["restart"])
    closed: list[int] = []
    window.close = lambda: closed.append(1)
    window._on_reload_clicked()
    assert "重启不可用" in window._hint_label.text()
    assert closed == []


def test_restart_dialog_three_choices_and_default_cancel():
    """确认框三态常量与默认选择(offscreen 构造,不 exec 不阻塞)。"""
    from renpy_overlay.settings_window import _RestartConfirmDialog

    _ensure_qapp()
    dialog = _RestartConfirmDialog()
    assert dialog.choice == _RestartConfirmDialog.CHOICE_CANCEL
    dialog._done(_RestartConfirmDialog.CHOICE_CLOSE)
    assert dialog.choice == _RestartConfirmDialog.CHOICE_CLOSE


# ------------------------------------------------------------------ 画面签名算法


def test_remote_signature_algo_spec_visible_in_remote_section():
    """双算法切换进设置窗口(遥控截图栏目):枚举 1/2,默认取 config 常量。"""
    spec = spec_by_key("remote_signature_algo")
    assert spec is not None
    assert spec.kind == KIND_ENUM
    assert spec.choices == ("1", "2")
    assert spec.default == config.DEFAULT_REMOTE_SIGNATURE_ALGO == 1
    assert spec in specs_for_section("遥控截图")  # 栏目归属
    assert "remote_signature_algo" in visible_spec_keys()
    assert "remote_signature_algo" not in hidden_spec_keys()


def test_remote_screenshot_aimer_count_spec_visible_in_remote_section():
    """瞄准器数量进设置窗口(遥控截图栏目):范围 1..可创建截图窗口数,上限同源。"""
    from renpy_overlay.layout import MAX_SCREENSHOT_WINDOWS

    spec = spec_by_key("remote_screenshot_aimer_count")
    assert spec is not None
    assert spec.kind == KIND_INT
    assert spec.default == config.DEFAULT_REMOTE_SCREENSHOT_AIMER_COUNT == 1
    assert spec.minimum == 1
    assert spec.maximum == config.MAX_REMOTE_SCREENSHOT_AIMER_COUNT == MAX_SCREENSHOT_WINDOWS
    assert spec in specs_for_section("遥控截图")  # 栏目归属
    assert "remote_screenshot_aimer_count" in visible_spec_keys()
    assert "remote_screenshot_aimer_count" not in hidden_spec_keys()


def test_remote_signature_algo_value_roundtrip():
    """config int ↔ 控件字符串往返:非法值回退默认,合法值原样落盘。"""
    spec = spec_by_key("remote_signature_algo")
    assert raw_value_for(spec, {"remote_signature_algo": 2}) == "2"
    assert raw_value_for(spec, {"remote_signature_algo": "1"}) == "1"
    assert raw_value_for(spec, {}) == "1"  # 缺键回退默认
    assert raw_value_for(spec, {"remote_signature_algo": 9}) == "1"  # 非法不在 choices
    assert commit_value(spec, "2") == "2"  # 枚举字符串原样落盘(与 translate_window_style 同款)
