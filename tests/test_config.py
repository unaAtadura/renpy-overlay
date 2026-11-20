"""本地配置加载的离线验证：首建默认值、非法内容回退、合法值读取。"""

from __future__ import annotations

import json

from renpy_overlay import config, prompts, translator


def test_missing_file_creates_defaults(tmp_path):
    target = tmp_path / "config.json"
    loaded = config.load_config(target)
    assert loaded == config.AppConfig()
    assert loaded.auto_translate is True
    assert loaded.auto_translate_interval == 1.0
    assert loaded.show_original_text is False
    assert loaded.translation_cache_size_kb == 512
    assert target.is_file(), "首次运行应自动创建配置文件"
    written = json.loads(target.read_text(encoding="utf-8"))
    assert written == {
        "auto_translate": True,
        "auto_translate_interval": 1.0,
        "show_original_text": False,
        "translation_cache_size_kb": 512,
        "api_base_url": "http://127.0.0.1:1234",
        "model": "",
        "api_key": "",
        "api_base_url_chat": "",
        "model_chat": "",
        "api_key_chat": "",
        "api_base_url_vision": "",
        "model_vision": "",
        "api_key_vision": "",
        "screenshot_prompt": prompts.DEFAULT_SCREENSHOT_PROMPT,
        "screenshot_retry_prompt": prompts.RETRY_SCREENSHOT_PROMPT,
        "screenshot_verify_translation": True,
        "api_base_url_asr": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model_asr": "qwen3-asr-flash",
        "api_key_asr": "",
        "api_base_url_asr_rt": "",
        "model_asr_rt": "qwen-audio-3.0-asr-flash-streaming",
        "api_key_asr_rt": "",
        "fullscreen_mode": "sdl",
        "subtitle_system_prompt": prompts.SUBTITLE_ZH_SYSTEM_PROMPT,
        "subtitle_max_line_chars": 16,
        "enable_thinking": False,
        "reasoning_effort": "none",
        "api_timeout": 30.0,
        "system_prompt": translator.DEFAULT_SYSTEM_PROMPT,
        "stream_window_width": 1000,
        "stream_window_height": 200,
        "stream_window_font_size": 18,
        "stream_window_line_spacing": 1.15,
        "stream_window_title_font_size": 12,
        "stream_window_title_gap": 2,
        "translate_window_style": 1,
        "body_fill_color": "#FFFFFF",
        "choice_log_window_width": 150,
        "choice_log_window_height": 300,
        "chat_window_width": 1000,
        "chat_window_height": 200,
        "screenshot_compress_percent": 10,
        "recording_duration": 8,
        "hotkey_main": "alt+t",
        "hotkey_window_1": "1",
        "hotkey_window_2": "2",
        "hotkey_window_3": "3",
        "hotkey_window_4": "4",
        "hotkey_window_5": "5",
        "hotkey_window_6": "6",
        "hotkey_window_7": "7",
        "hotkey_window_8": "8",
        "hotkey_window_9": "",
        "hotkey_window_10": "",
        "hotkey_window_11": "",
        "hotkey_window_12": "",
        "hotkey_mouse_escape": "alt+o",
        "remote_screenshot_enable": True,
        "remote_screenshot_hide": True,
        "remote_screenshot_interval": 0.5,
        "remote_cache_size_count": 50,
        "remote_cache_persist_enable": False,
        "remote_cache_db_size_count": 40000,
        "remote_settle_frames": 3,
        "remote_signature_algo": 1,
        "remote_auto_store_enable": False,
        "remote_screenshot_aimer_count": 1,
        "remote_screenshot_diameterA": 50,
        "remote_screenshot_diameterB": 50,
        "max_concurrency": 4,
        "initial_concurrency": 1,
        "concurrency_increase_after": 6,
        "latency_guard_seconds": 15.0,
        "circuit_break_threshold": 5,
        "retries": 2,
        "include_tl_strings": True,
        "tl_langs": [],
        "last_game_dir": "",
        "quick_menu_anchor_diameter": 40,
        "screenshot_api_concurrency": 3,
        "display_hold_seconds": 1.2,
    }


def test_default_file_key_order_matches_target(tmp_path):
    """默认配置文件的键顺序固定（回归保护：意外增删或移动键立即失败）。"""
    target = tmp_path / "config.json"
    config.load_config(target)
    written = json.loads(target.read_text(encoding="utf-8"))
    assert list(written) == [
        "auto_translate",
        "auto_translate_interval",
        "show_original_text",
        "translation_cache_size_kb",
        "api_base_url",
        "model",
        "api_key",
        "api_base_url_chat",
        "model_chat",
        "api_key_chat",
        "api_base_url_vision",
        "model_vision",
        "api_key_vision",
        "screenshot_prompt",
        "screenshot_retry_prompt",
        "screenshot_verify_translation",
        "api_base_url_asr",
        "model_asr",
        "api_key_asr",
        "api_base_url_asr_rt",
        "model_asr_rt",
        "api_key_asr_rt",
        "fullscreen_mode",
        "subtitle_system_prompt",
        "subtitle_max_line_chars",
        "enable_thinking",
        "reasoning_effort",
        "api_timeout",
        "system_prompt",
        "stream_window_width",
        "stream_window_height",
        "stream_window_font_size",
        "stream_window_line_spacing",
        "stream_window_title_font_size",
        "stream_window_title_gap",
        "translate_window_style",
        "body_fill_color",
        "choice_log_window_width",
        "choice_log_window_height",
        "chat_window_width",
        "chat_window_height",
        "screenshot_compress_percent",
        "recording_duration",
        "hotkey_main",
        "hotkey_window_1",
        "hotkey_window_2",
        "hotkey_window_3",
        "hotkey_window_4",
        "hotkey_window_5",
        "hotkey_window_6",
        "hotkey_window_7",
        "hotkey_window_8",
        "hotkey_window_9",
        "hotkey_window_10",
        "hotkey_window_11",
        "hotkey_window_12",
        "hotkey_mouse_escape",
        "remote_screenshot_enable",
        "remote_screenshot_hide",
        "remote_screenshot_interval",
        "remote_cache_size_count",
        "remote_cache_persist_enable",
        "remote_cache_db_size_count",
        "remote_settle_frames",
        "remote_signature_algo",
        "remote_auto_store_enable",
        "remote_screenshot_aimer_count",
        "remote_screenshot_diameterA",
        "remote_screenshot_diameterB",
        "max_concurrency",
        "initial_concurrency",
        "concurrency_increase_after",
        "latency_guard_seconds",
        "circuit_break_threshold",
        "retries",
        "include_tl_strings",
        "tl_langs",
        "last_game_dir",
        "quick_menu_anchor_diameter",
        "screenshot_api_concurrency",
        "display_hold_seconds",
    ]


def test_remote_signature_algo_legal_values(tmp_path):
    """画面签名算法:1/2 及其整数等价形态生效(字符串数字/整值浮点同 translate_window_style 口径)。"""
    target = tmp_path / "config.json"
    for value, expected in ((1, 1), (2, 2), ("1", 1), ("2", 2), (2.0, 2)):
        target.write_text(json.dumps({"remote_signature_algo": value}), encoding="utf-8")
        assert config.load_config(target).remote_signature_algo == expected, f"{value!r} 应生效"


def test_remote_signature_algo_illegal_falls_back(tmp_path, caplog):
    """非整数 / 非 1/2 / bool 等非法值一律回退 1(精确哈希)并记警告日志。"""
    target = tmp_path / "config.json"
    for bad in (0, 3, -1, 1.5, "3", "abc", True, False, None, [2]):
        target.write_text(json.dumps({"remote_signature_algo": bad}), encoding="utf-8")
        loaded = config.load_config(target)
        assert loaded.remote_signature_algo == 1, f"{bad!r} 应回退默认"
        assert "remote_signature_algo" in caplog.text


def test_api_defaults_loaded(tmp_path):
    target = tmp_path / "config.json"
    loaded = config.load_config(target)
    # base_url / system_prompt 仍与 translator 模块常量同源；超时改为独立的 30 秒默认
    assert loaded.api_base_url == translator.DEFAULT_BASE_URL
    assert loaded.api_timeout == config.DEFAULT_API_TIMEOUT == 30.0
    assert loaded.system_prompt == translator.DEFAULT_SYSTEM_PROMPT
    assert loaded.model == ""
    assert loaded.api_key == ""
    assert loaded.enable_thinking is False  # 思考模式默认关闭
    assert loaded.reasoning_effort == "none"  # 与 translator 默认常量一致


def test_reasoning_effort_loaded(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"reasoning_effort": "low"}), encoding="utf-8")
    assert config.load_config(target).reasoning_effort == "low"


def test_screenshot_compress_percent_loaded(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"screenshot_compress_percent": 25}), encoding="utf-8")
    assert config.load_config(target).screenshot_compress_percent == 25


# ---- 遥控截图（remote screenshot）三配置项 ---------------------------------------


def test_remote_screenshot_defaults_loaded(tmp_path):
    target = tmp_path / "config.json"
    loaded = config.load_config(target)
    assert loaded.remote_screenshot_enable is True
    assert loaded.remote_screenshot_hide is True  # 缺省键回退 True（生成后保持隐藏）
    assert loaded.remote_screenshot_interval == 0.5
    assert loaded.remote_cache_size_count == 50
    assert loaded.remote_cache_persist_enable is False  # 默认关（持久化是显式可选增强）
    assert loaded.remote_cache_db_size_count == 40000
    assert loaded.remote_settle_frames == 3  # 稳定窗口默认 3 帧（1.0s 确认窗）
    assert loaded.remote_screenshot_aimer_count == 1  # 瞄准器默认 1（单装填既有行为）
    assert loaded.remote_screenshot_diameter_a == 50
    assert loaded.remote_screenshot_diameter_b == 50


def test_remote_screenshot_values_loaded(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps(
            {
                "remote_screenshot_enable": False,
                "remote_screenshot_hide": True,
                "remote_screenshot_interval": 1.5,
                "remote_cache_size_count": 20,
                "remote_screenshot_diameterA": 150,
                "remote_screenshot_diameterB": 80,
            }
        ),
        encoding="utf-8",
    )
    loaded = config.load_config(target)
    assert loaded.remote_screenshot_enable is False
    assert loaded.remote_screenshot_hide is True
    assert loaded.remote_screenshot_interval == 1.5
    assert loaded.remote_cache_size_count == 20
    assert loaded.remote_screenshot_diameter_a == 150
    assert loaded.remote_screenshot_diameter_b == 80


def test_remote_screenshot_invalid_values_fall_back(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps(
            {
                "remote_screenshot_enable": "yes",  # 非布尔
                "remote_screenshot_hide": "no",  # 非布尔
                "remote_screenshot_diameterA": "big",  # 非数字
                "remote_screenshot_diameterB": -5,  # 负数
            }
        ),
        encoding="utf-8",
    )
    loaded = config.load_config(target)
    assert loaded.remote_screenshot_enable is True
    assert loaded.remote_screenshot_hide is True  # 非布尔回退默认 True
    assert loaded.remote_screenshot_diameter_a == 50
    assert loaded.remote_screenshot_diameter_b == 50


def test_remote_screenshot_hide_explicit_false(tmp_path):
    """显式写入 false 同样得到 False（与缺省回退区分，true/false 两分支全覆盖）。"""
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"remote_screenshot_hide": False}), encoding="utf-8")
    assert config.load_config(target).remote_screenshot_hide is False


def test_remote_screenshot_small_diameter_falls_back(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps({"remote_screenshot_diameterA": 10}),  # 低于下限 20
        encoding="utf-8",
    )
    assert config.load_config(target).remote_screenshot_diameter_a == 50


def test_remote_automation_invalid_values_fall_back(tmp_path):
    """自动化两新键：类型不对或低于下限都回退默认（间隔≥0.1s，条数≥1）。"""
    target = tmp_path / "config.json"
    for bad_interval, bad_count in (
        ("fast", 0),  # 类型错 / 低于下限
        (0.01, -5),  # 均低于下限
        (True, False),  # bool 是 int 子类，不算合法数字
    ):
        target.write_text(
            json.dumps(
                {
                    "remote_screenshot_interval": bad_interval,
                    "remote_cache_size_count": bad_count,
                }
            ),
            encoding="utf-8",
        )
        loaded = config.load_config(target)
        assert loaded.remote_screenshot_interval == 0.5, f"interval={bad_interval!r} 应回退默认"
        assert loaded.remote_cache_size_count == 50, f"count={bad_count!r} 应回退默认"


# ---- 遥控器自动化持久化缓存（remote cache persist）两配置项 ----------------------


def test_remote_cache_persist_values_loaded(tmp_path):
    """持久化缓存两新键：合法值生效（开关 true、上限合法正整数）。"""
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps({"remote_cache_persist_enable": True, "remote_cache_db_size_count": 8000}),
        encoding="utf-8",
    )
    loaded = config.load_config(target)
    assert loaded.remote_cache_persist_enable is True
    assert loaded.remote_cache_db_size_count == 8000


def test_remote_cache_persist_invalid_values_fall_back(tmp_path):
    """持久化缓存两新键：类型错/低于下限回退默认（开关 false，上限 40000）。"""
    target = tmp_path / "config.json"
    for bad_enable, bad_size in (
        ("yes", "big"),  # 类型错
        (1, 0),  # int 不是布尔 / 低于下限
        (False, -5),  # enable 合法生效 False；size 低于下限回退默认
    ):
        target.write_text(
            json.dumps(
                {
                    "remote_cache_persist_enable": bad_enable,
                    "remote_cache_db_size_count": bad_size,
                }
            ),
            encoding="utf-8",
        )
        loaded = config.load_config(target)
        assert loaded.remote_cache_persist_enable is False, (
            f"enable={bad_enable!r} 应回退或合法生效为 False"
        )
        assert loaded.remote_cache_db_size_count == 40000, f"size={bad_size!r} 应回退默认"


def test_remote_settle_frames_loaded_and_fall_back(tmp_path):
    """稳定窗口帧数：合法值生效；缺省/类型错/低于下限回退默认 3（下限 1）。"""
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"remote_settle_frames": 5}), encoding="utf-8")
    assert config.load_config(target).remote_settle_frames == 5
    for bad in ("fast", 0, -1, True):
        target.write_text(json.dumps({"remote_settle_frames": bad}), encoding="utf-8")
        loaded = config.load_config(target)
        assert loaded.remote_settle_frames == 3, f"{bad!r} 应回退默认 3"


def test_remote_screenshot_aimer_count_loaded_and_fall_back(tmp_path, caplog):
    """瞄准器数量：合法值生效；缺省/类型错/越界回退默认 1（上限=截图窗口数 8）。"""
    from renpy_overlay.layout import MAX_SCREENSHOT_WINDOWS

    target = tmp_path / "config.json"
    for value in (1, 2, 4, MAX_SCREENSHOT_WINDOWS):  # 上限取可创建截图窗口数（同源常量）
        target.write_text(json.dumps({"remote_screenshot_aimer_count": value}), encoding="utf-8")
        assert config.load_config(target).remote_screenshot_aimer_count == value, (
            f"{value!r} 应生效"
        )
    for bad in (0, -1, MAX_SCREENSHOT_WINDOWS + 1, "3", True, None, 1.5):
        target.write_text(json.dumps({"remote_screenshot_aimer_count": bad}), encoding="utf-8")
        loaded = config.load_config(target)
        assert loaded.remote_screenshot_aimer_count == 1, f"{bad!r} 应回退默认 1"
        assert "remote_screenshot_aimer_count" in caplog.text


def test_screenshot_compress_percent_out_of_range_falls_back(tmp_path):
    target = tmp_path / "config.json"
    for bad in (0, 101, -10, True, "10", None):
        target.write_text(json.dumps({"screenshot_compress_percent": bad}), encoding="utf-8")
        loaded = config.load_config(target)
        assert loaded.screenshot_compress_percent == 10, f"{bad!r} 应回退默认"


# ------------------------------------------------------------- AI 对话窗口专用链路


def test_api_base_url_chat_loaded_and_fallback(tmp_path):
    """chat 基址：合法值生效；缺键/空串/类型非法均回退空串（空 = 使用方回退主链路）。"""
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"api_base_url_chat": "http://127.0.0.1:9999"}), encoding="utf-8")
    assert config.load_config(target).api_base_url_chat == "http://127.0.0.1:9999"
    target.write_text("{}", encoding="utf-8")  # 缺键：回退空串
    assert config.load_config(target).api_base_url_chat == ""
    target.write_text(json.dumps({"api_base_url_chat": ""}), encoding="utf-8")  # 空串 = 跟随主链路
    loaded = config.load_config(target)
    assert loaded.api_base_url_chat == ""
    assert (loaded.api_base_url_chat or loaded.api_base_url) == loaded.api_base_url
    for bad in (123, None, ["url"], True):
        target.write_text(json.dumps({"api_base_url_chat": bad}), encoding="utf-8")
        assert config.load_config(target).api_base_url_chat == "", f"{bad!r}"


def test_model_chat_loaded_and_fallback(tmp_path):
    """chat 模型：合法值生效；缺键/空串/类型非法均回退空串（空 = 使用方回退主链路）。"""
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"model_chat": "qwen3.5-9b"}), encoding="utf-8")
    assert config.load_config(target).model_chat == "qwen3.5-9b"
    target.write_text("{}", encoding="utf-8")  # 缺键：回退空串
    assert config.load_config(target).model_chat == ""
    target.write_text(json.dumps({"model_chat": ""}), encoding="utf-8")  # 空串 = 跟随主链路
    loaded = config.load_config(target)
    assert loaded.model_chat == ""
    assert (loaded.model_chat or loaded.model) == loaded.model
    for bad in (123, None, ["m"], True):
        target.write_text(json.dumps({"model_chat": bad}), encoding="utf-8")
        assert config.load_config(target).model_chat == "", f"{bad!r}"


def test_api_key_chat_loaded_and_fallback(tmp_path):
    """chat 密钥：合法值生效；缺键/空串/类型非法均回退空串（空 = 使用方回退主链路）。"""
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"api_key_chat": "sk-chat"}), encoding="utf-8")
    assert config.load_config(target).api_key_chat == "sk-chat"
    target.write_text("{}", encoding="utf-8")  # 缺键：回退空串
    assert config.load_config(target).api_key_chat == ""
    target.write_text(json.dumps({"api_key_chat": ""}), encoding="utf-8")  # 空串 = 跟随主链路
    loaded = config.load_config(target)
    assert loaded.api_key_chat == ""
    assert (loaded.api_key_chat or loaded.api_key) == loaded.api_key
    for bad in (123, None, ["sk"], True):
        target.write_text(json.dumps({"api_key_chat": bad}), encoding="utf-8")
        assert config.load_config(target).api_key_chat == "", f"{bad!r}"


def test_api_base_url_vision_loaded_and_fallback(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps({"api_base_url_vision": "http://127.0.0.1:9999"}), encoding="utf-8"
    )
    assert config.load_config(target).api_base_url_vision == "http://127.0.0.1:9999"
    target.write_text("{}", encoding="utf-8")  # 缺键：回退空串（空 = 跟随主链路 api_base_url）
    assert config.load_config(target).api_base_url_vision == ""
    for bad in (123, None, ["url"]):
        target.write_text(json.dumps({"api_base_url_vision": bad}), encoding="utf-8")
        assert config.load_config(target).api_base_url_vision == "", f"{bad!r}"


def test_model_vision_loaded_and_fallback(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"model_vision": "qwen-vl"}), encoding="utf-8")
    assert config.load_config(target).model_vision == "qwen-vl"
    target.write_text("{}", encoding="utf-8")  # 缺键：回退空串（空 = 自动发现视觉模型）
    assert config.load_config(target).model_vision == ""
    for bad in (123, None, ["vl"]):
        target.write_text(json.dumps({"model_vision": bad}), encoding="utf-8")
        assert config.load_config(target).model_vision == "", f"{bad!r}"


def test_api_key_vision_loaded_and_fallback(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"api_key_vision": "sk-vl"}), encoding="utf-8")
    assert config.load_config(target).api_key_vision == "sk-vl"
    target.write_text("{}", encoding="utf-8")  # 缺键：回退空串（空 = 不携带鉴权头）
    assert config.load_config(target).api_key_vision == ""
    for bad in (123, None, ["k"]):
        target.write_text(json.dumps({"api_key_vision": bad}), encoding="utf-8")
        assert config.load_config(target).api_key_vision == "", f"{bad!r}"


# ---------------------------------------------------------------- 语音识别（ASR）


def test_api_base_url_asr_loaded_and_fixed_default(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps({"api_base_url_asr": "http://workspace.example/compatible-mode/v1"}),
        encoding="utf-8",
    )
    assert (
        config.load_config(target).api_base_url_asr == "http://workspace.example/compatible-mode/v1"
    )
    target.write_text("{}", encoding="utf-8")  # 缺键：回退 DashScope 默认端点（不再跟随主链路）
    assert (
        config.load_config(target).api_base_url_asr
        == "https://dashscope.aliyuncs.com/compatible-mode/v1"
    )
    target.write_text(json.dumps({"api_base_url_asr": ""}), encoding="utf-8")
    assert (
        config.load_config(target).api_base_url_asr
        == "https://dashscope.aliyuncs.com/compatible-mode/v1"
    )
    for bad in (123, None, ["url"]):
        target.write_text(json.dumps({"api_base_url_asr": bad}), encoding="utf-8")
        assert (
            config.load_config(target).api_base_url_asr
            == "https://dashscope.aliyuncs.com/compatible-mode/v1"
        ), f"{bad!r}"


def test_model_asr_loaded_and_fixed_default(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"model_asr": "qwen-omni"}), encoding="utf-8")
    assert config.load_config(target).model_asr == "qwen-omni"  # 高级用户显式值仍尊重
    target.write_text("{}", encoding="utf-8")  # 缺键：回退固定模型（不再跟随主链路）
    assert config.load_config(target).model_asr == "qwen3-asr-flash"
    target.write_text(json.dumps({"model_asr": ""}), encoding="utf-8")  # 空串：回退固定模型
    assert config.load_config(target).model_asr == "qwen3-asr-flash"
    target.write_text(json.dumps({"model_asr": "   "}), encoding="utf-8")
    assert config.load_config(target).model_asr == "qwen3-asr-flash"
    for bad in (123, None, ["m"]):
        target.write_text(json.dumps({"model_asr": bad}), encoding="utf-8")
        assert config.load_config(target).model_asr == "qwen3-asr-flash", f"{bad!r}"


def test_api_key_asr_loaded_and_fallback(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"api_key_asr": "sk-asr"}), encoding="utf-8")
    assert config.load_config(target).api_key_asr == "sk-asr"
    target.write_text("{}", encoding="utf-8")  # 缺键：回退空串（空 = 跟随主链路 api_key）
    assert config.load_config(target).api_key_asr == ""
    for bad in (123, None, ["k"]):
        target.write_text(json.dumps({"api_key_asr": bad}), encoding="utf-8")
        assert config.load_config(target).api_key_asr == "", f"{bad!r}"


# ---------------------------------------------------- 实时语音识别（ASR-RT）三键


def test_api_base_url_asr_rt_loaded_and_fallback(tmp_path):
    """实时识别基址：合法值生效；缺键/类型不符回退空串（不回退其它链路）。"""
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps({"api_base_url_asr_rt": "https://dashscope.example/compatible-mode/v1"}),
        encoding="utf-8",
    )
    assert (
        config.load_config(target).api_base_url_asr_rt
        == "https://dashscope.example/compatible-mode/v1"
    )
    target.write_text("{}", encoding="utf-8")
    assert config.load_config(target).api_base_url_asr_rt == ""
    for bad in (123, None, ["url"]):
        target.write_text(json.dumps({"api_base_url_asr_rt": bad}), encoding="utf-8")
        assert config.load_config(target).api_base_url_asr_rt == "", f"{bad!r}"


def test_model_asr_rt_loaded_and_fixed_default(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"model_asr_rt": "qwen3-asr-flash-realtime"}), encoding="utf-8")
    assert config.load_config(target).model_asr_rt == "qwen3-asr-flash-realtime"
    target.write_text("{}", encoding="utf-8")
    assert config.load_config(target).model_asr_rt == "qwen-audio-3.0-asr-flash-streaming"
    target.write_text(json.dumps({"model_asr_rt": ""}), encoding="utf-8")
    assert config.load_config(target).model_asr_rt == "qwen-audio-3.0-asr-flash-streaming"
    for bad in (123, None, ["m"]):
        target.write_text(json.dumps({"model_asr_rt": bad}), encoding="utf-8")
        assert config.load_config(target).model_asr_rt == "qwen-audio-3.0-asr-flash-streaming", (
            f"{bad!r}"
        )


def test_api_key_asr_rt_loaded_and_fallback(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"api_key_asr_rt": "sk-asr-rt"}), encoding="utf-8")
    assert config.load_config(target).api_key_asr_rt == "sk-asr-rt"
    target.write_text("{}", encoding="utf-8")
    assert config.load_config(target).api_key_asr_rt == ""
    for bad in (123, None, ["k"]):
        target.write_text(json.dumps({"api_key_asr_rt": bad}), encoding="utf-8")
        assert config.load_config(target).api_key_asr_rt == "", f"{bad!r}"


def test_asr_rt_empty_does_not_inherit_other_chains(tmp_path):
    """基址/密钥不回退（需求确认）；模型固定默认值，不借主链路/asr 模型。"""
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps(
            {
                "api_base_url": "https://main.example",
                "model": "main-model",
                "api_key": "sk-main",
                "api_base_url_asr": "https://asr.example",
                "model_asr": "asr-model",
                "api_key_asr": "sk-asr",
            }
        ),
        encoding="utf-8",
    )
    loaded = config.load_config(target)
    assert loaded.api_base_url_asr_rt == ""
    assert loaded.model_asr_rt == config.DEFAULT_MODEL_ASR_RT
    assert loaded.model_asr_rt != "asr-model"
    assert loaded.api_key_asr_rt == ""


# ---------------------------------------------------------------- 听歌识曲


def test_recording_duration_loaded(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"recording_duration": 12}), encoding="utf-8")
    assert config.load_config(target).recording_duration == 12


def test_recording_duration_defaults_when_missing(tmp_path):
    target = tmp_path / "config.json"
    target.write_text("{}", encoding="utf-8")  # 缺键：回退默认 8 秒
    assert config.load_config(target).recording_duration == config.DEFAULT_RECORDING_DURATION


def test_recording_duration_invalid_types_fall_back(tmp_path):
    target = tmp_path / "config.json"
    for bad in ("8", True, 8.5, None, [8]):  # bool 不算数字、非整数浮点回退
        target.write_text(json.dumps({"recording_duration": bad}), encoding="utf-8")
        loaded = config.load_config(target)
        assert loaded.recording_duration == config.DEFAULT_RECORDING_DURATION, f"{bad!r}"


def test_recording_duration_below_minimum_falls_back(tmp_path):
    """低于下限 3 秒的采样难以命中指纹库，回退默认。"""
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"recording_duration": 2}), encoding="utf-8")
    assert config.load_config(target).recording_duration == config.DEFAULT_RECORDING_DURATION


# ---------------------------------------------------------------- 截图翻译快捷键


def test_hotkey_defaults_loaded(tmp_path):
    target = tmp_path / "config.json"
    loaded = config.load_config(target)
    assert loaded.hotkey_main == "alt+t"
    # 1-8 默认数字；9-12 默认空串（未绑定，新增槽位）
    assert loaded.hotkey_windows == tuple(str(i) for i in range(1, 9)) + ("",) * 4


def test_hotkey_values_loaded(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps({"hotkey_main": "ctrl+shift+k", "hotkey_window_1": "f2"}),
        encoding="utf-8",
    )
    loaded = config.load_config(target)
    assert loaded.hotkey_main == "ctrl+shift+k"
    assert loaded.hotkey_windows[0] == "f2"
    assert loaded.hotkey_windows[1] == "2"  # 未配置的窗口键保持默认


def test_hotkey_invalid_format_falls_back(tmp_path):
    target = tmp_path / "config.json"
    for bad in ("ctrl", "1+2", "foo", "ctrl+", "???", ""):
        target.write_text(json.dumps({"hotkey_main": bad}), encoding="utf-8")
        loaded = config.load_config(target)
        assert loaded.hotkey_main == "alt+t", f"{bad!r} 应回退默认"


def test_hotkey_invalid_type_falls_back(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"hotkey_main": 123, "hotkey_window_3": None}), encoding="utf-8")
    loaded = config.load_config(target)
    assert loaded.hotkey_main == "alt+t"
    assert loaded.hotkey_windows[2] == "3"


def test_hotkey_window_empty_means_unbound(tmp_path, caplog):
    """窗口键允许空串（未绑定）：1-12 任一窗口置空 = 空值，不报警不报错。"""
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps({"hotkey_window_1": "", "hotkey_window_9": "  "}), encoding="utf-8"
    )
    loaded = config.load_config(target)
    assert loaded.hotkey_windows[0] == ""  # 第 1 个窗口置空 → 未绑定
    assert loaded.hotkey_windows[8] == ""  # 第 9 个窗口空白 → 未绑定
    assert "hotkey_window_1" not in caplog.text  # 空值不产生回退警告
    assert "hotkey_window_9" not in caplog.text


def test_hotkey_window_invalid_nonempty_falls_back_with_warning(tmp_path, caplog):
    """窗口键非空但无法解析：沿用既有策略回退该槽默认值并记 WARNING。"""
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps({"hotkey_window_1": "foo", "hotkey_window_9": "bar"}),
        encoding="utf-8",
    )
    loaded = config.load_config(target)
    assert loaded.hotkey_windows[0] == "1"  # 回退该槽默认值
    assert loaded.hotkey_windows[8] == ""  # 9-12 的默认值为空（未绑定）
    assert "hotkey_window_1" in caplog.text and "hotkey_window_9" in caplog.text


def test_hotkey_main_rejects_empty(tmp_path):
    """非窗口键（主开关/逃脱键）不允许空值：仍回退默认（语义上必须可用）。"""
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"hotkey_main": "", "hotkey_mouse_escape": ""}), encoding="utf-8")
    loaded = config.load_config(target)
    assert loaded.hotkey_main == "alt+t"
    assert loaded.hotkey_mouse_escape == "alt+o"


def test_hotkey_mouse_escape_loaded(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"hotkey_mouse_escape": "ctrl+alt+k"}), encoding="utf-8")
    assert config.load_config(target).hotkey_mouse_escape == "ctrl+alt+k"


def test_hotkey_mouse_escape_defaults_when_missing(tmp_path):
    target = tmp_path / "config.json"
    target.write_text("{}", encoding="utf-8")  # 缺键：回退默认 alt+o
    loaded = config.load_config(target)
    assert loaded.hotkey_mouse_escape == "alt+o"
    assert loaded.hotkey_mouse_escape == config.DEFAULT_HOTKEY_MOUSE_ESCAPE


def test_hotkey_mouse_escape_invalid_falls_back(tmp_path):
    target = tmp_path / "config.json"
    for bad in ("ctrl", "1+2", "foo", "ctrl+", 123, None):  # 格式非法与类型非法
        target.write_text(json.dumps({"hotkey_mouse_escape": bad}), encoding="utf-8")
        loaded = config.load_config(target)
        assert loaded.hotkey_mouse_escape == "alt+o", f"{bad!r} 应回退默认"


def test_reasoning_effort_invalid_falls_back(tmp_path):
    target = tmp_path / "config.json"
    for bad in (123, True, None, ["low"]):
        target.write_text(json.dumps({"reasoning_effort": bad}), encoding="utf-8")
        assert config.load_config(target).reasoning_effort == "none", f"{bad!r}"


def test_enable_thinking_loaded(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"enable_thinking": True}), encoding="utf-8")
    assert config.load_config(target).enable_thinking is True


def test_enable_thinking_invalid_falls_back(tmp_path):
    target = tmp_path / "config.json"
    for bad in ("yes", 1, "false", None):
        target.write_text(json.dumps({"enable_thinking": bad}), encoding="utf-8")
        assert config.load_config(target).enable_thinking is False, f"{bad!r}"


def test_api_values_loaded(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps(
            {
                "api_base_url": "https://api.deepseek.com",
                "api_timeout": 5.5,
                "system_prompt": "只输出译文",
                "model": "deepseek-chat",
                "api_key": "sk-test",
            }
        ),
        encoding="utf-8",
    )
    loaded = config.load_config(target)
    assert loaded.api_base_url == "https://api.deepseek.com"
    assert loaded.api_timeout == 5.5
    assert loaded.system_prompt == "只输出译文"
    assert loaded.model == "deepseek-chat"
    assert loaded.api_key == "sk-test"


def test_api_invalid_types_fall_back_per_field(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps(
            {
                "api_base_url": 123,
                "api_timeout": True,  # bool 不得当数字
                "system_prompt": [],
                "model": 7,
                "api_key": None,
            }
        ),
        encoding="utf-8",
    )
    loaded = config.load_config(target)
    assert loaded.api_base_url == translator.DEFAULT_BASE_URL
    assert loaded.api_timeout == config.DEFAULT_API_TIMEOUT
    assert loaded.system_prompt == translator.DEFAULT_SYSTEM_PROMPT
    assert loaded.model == ""
    assert loaded.api_key == ""


def test_api_base_url_empty_falls_back(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"api_base_url": "   "}), encoding="utf-8")
    assert config.load_config(target).api_base_url == translator.DEFAULT_BASE_URL


def test_api_timeout_non_positive_falls_back(tmp_path):
    target = tmp_path / "config.json"
    for bad in (0, -3.5):
        target.write_text(json.dumps({"api_timeout": bad}), encoding="utf-8")
        assert config.load_config(target).api_timeout == config.DEFAULT_API_TIMEOUT, f"{bad!r}"


def test_prompt_config_defaults(tmp_path):
    """新键缺省时默认值与 prompts 常量同源（与历史行为逐字节一致）。"""
    loaded = config.load_config(tmp_path / "config.json")
    assert loaded.screenshot_prompt == prompts.DEFAULT_SCREENSHOT_PROMPT
    assert loaded.screenshot_retry_prompt == prompts.RETRY_SCREENSHOT_PROMPT
    assert loaded.screenshot_verify_translation is True
    assert loaded.subtitle_system_prompt == prompts.SUBTITLE_ZH_SYSTEM_PROMPT
    assert loaded.subtitle_max_line_chars == 16


def test_prompt_config_values_loaded(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps(
            {
                "screenshot_prompt": "Translate into English.",
                "screenshot_retry_prompt": "Output English only.",
                "screenshot_verify_translation": False,
                "subtitle_system_prompt": "translate into english",
                "subtitle_max_line_chars": 40,
            }
        ),
        encoding="utf-8",
    )
    loaded = config.load_config(target)
    assert loaded.screenshot_prompt == "Translate into English."
    assert loaded.screenshot_retry_prompt == "Output English only."
    assert loaded.screenshot_verify_translation is False
    assert loaded.subtitle_system_prompt == "translate into english"
    assert loaded.subtitle_max_line_chars == 40


def test_prompt_config_invalid_values_fall_back(tmp_path, caplog):
    """类型不对 / 空白串 / 越界 → 逐项回退默认值并记 WARNING。"""
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps(
            {
                "screenshot_prompt": ["x"],
                "screenshot_retry_prompt": "   ",
                "screenshot_verify_translation": "yes",
                "subtitle_system_prompt": 7,
                "subtitle_max_line_chars": 999,
            }
        ),
        encoding="utf-8",
    )
    loaded = config.load_config(target)
    assert loaded.screenshot_prompt == prompts.DEFAULT_SCREENSHOT_PROMPT
    assert loaded.screenshot_retry_prompt == prompts.RETRY_SCREENSHOT_PROMPT
    assert loaded.screenshot_verify_translation is True
    assert loaded.subtitle_system_prompt == prompts.SUBTITLE_ZH_SYSTEM_PROMPT
    assert loaded.subtitle_max_line_chars == 16
    for key in (
        "screenshot_prompt",
        "screenshot_retry_prompt",
        "screenshot_verify_translation",
        "subtitle_system_prompt",
        "subtitle_max_line_chars",
    ):
        assert key in caplog.text


def test_translation_cache_size_kb_loaded(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"translation_cache_size_kb": 128}), encoding="utf-8")
    assert config.load_config(target).translation_cache_size_kb == 128


def test_translation_cache_size_kb_missing_defaults(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"auto_translate": True}), encoding="utf-8")
    assert config.load_config(target).translation_cache_size_kb == 512


def test_translation_cache_size_kb_invalid_falls_back(tmp_path):
    target = tmp_path / "config.json"
    for bad in ("big", 0, -5, True):
        target.write_text(json.dumps({"translation_cache_size_kb": bad}), encoding="utf-8")
        assert config.load_config(target).translation_cache_size_kb == 512, f"{bad!r}"


def test_valid_values_loaded(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps(
            {"auto_translate": True, "auto_translate_interval": 1.5, "show_original_text": False}
        ),
        encoding="utf-8",
    )
    loaded = config.load_config(target)
    assert loaded.auto_translate is True
    assert loaded.auto_translate_interval == 1.5
    assert loaded.show_original_text is False


def test_show_original_text_missing_defaults_to_false(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"auto_translate": True}), encoding="utf-8")
    assert config.load_config(target).show_original_text is False


def test_show_original_text_invalid_falls_back(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"show_original_text": "no"}), encoding="utf-8")
    assert config.load_config(target).show_original_text is False


def test_extra_keys_are_ignored(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"auto_translate": True, "future_option": 42}), encoding="utf-8")
    loaded = config.load_config(target)
    assert loaded.auto_translate is True
    assert loaded.auto_translate_interval == 1.0


# ---------------------------------------------------------------- 流式悬浮窗


def test_stream_window_defaults(tmp_path):
    target = tmp_path / "config.json"
    loaded = config.load_config(target)
    assert loaded.stream_window_font_size == 18
    assert loaded.stream_window_line_spacing == 1.15
    assert loaded.stream_window_title_font_size == 12
    assert loaded.stream_window_title_gap == 2


def test_stream_window_values_loaded(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps(
            {
                "stream_window_font_size": 18,
                "stream_window_line_spacing": 1.2,
                "stream_window_title_font_size": 10,
                "stream_window_title_gap": 0,
            }
        ),
        encoding="utf-8",
    )
    loaded = config.load_config(target)
    assert loaded.stream_window_font_size == 18
    assert loaded.stream_window_line_spacing == 1.2
    assert loaded.stream_window_title_font_size == 10
    assert loaded.stream_window_title_gap == 0  # 间距允许 0


def test_stream_window_integer_float_accepted(tmp_path):
    """整值浮点（16.0）等价于整数 16；非整数浮点字号回退。"""
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"stream_window_font_size": 16.0}), encoding="utf-8")
    assert config.load_config(target).stream_window_font_size == 16
    target.write_text(json.dumps({"stream_window_font_size": 16.5}), encoding="utf-8")
    assert config.load_config(target).stream_window_font_size == 18


def test_stream_window_invalid_types_fall_back_per_field(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps(
            {
                "stream_window_font_size": True,  # bool 不得当数字
                "stream_window_line_spacing": "big",
                "stream_window_title_font_size": None,
                "stream_window_title_gap": [2],
            }
        ),
        encoding="utf-8",
    )
    loaded = config.load_config(target)
    assert loaded.stream_window_font_size == 18
    assert loaded.stream_window_line_spacing == 1.15
    assert loaded.stream_window_title_font_size == 12
    assert loaded.stream_window_title_gap == 2


def test_stream_window_out_of_range_falls_back(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps(
            {
                "stream_window_font_size": 3,  # 低于下限 6
                "stream_window_line_spacing": 0.5,  # 低于下限 1.0
                "stream_window_title_font_size": 0,
                "stream_window_title_gap": -2,
            }
        ),
        encoding="utf-8",
    )
    loaded = config.load_config(target)
    assert loaded.stream_window_font_size == 18
    assert loaded.stream_window_line_spacing == 1.15
    assert loaded.stream_window_title_font_size == 12
    assert loaded.stream_window_title_gap == 2


def test_stream_window_size_loaded_and_fallback(tmp_path):
    """正文窗尺寸：默认 1000x200；合法值生效；类型不符 / 越界逐项回退。"""
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps({"stream_window_width": 1000, "stream_window_height": 300}),
        encoding="utf-8",
    )
    loaded = config.load_config(target)
    assert loaded.stream_window_width == 1000
    assert loaded.stream_window_height == 300
    for bad in ("wide", True, 100.5):  # 类型不符（bool 不算数字、非整数浮点）
        target.write_text(json.dumps({"stream_window_width": bad}), encoding="utf-8")
        assert config.load_config(target).stream_window_width == 1000, f"{bad!r}"
    target.write_text(json.dumps({"stream_window_height": 40}), encoding="utf-8")
    assert config.load_config(target).stream_window_height == 200  # 低于下限 80
    target.write_text(json.dumps({"stream_window_width": 100}), encoding="utf-8")
    assert config.load_config(target).stream_window_width == 1000  # 低于下限 240


# ---------------------------------------------------------- 流式窗口样式开关


def test_translate_window_style_defaults_loaded(tmp_path):
    """缺键回退默认 1（= 当前样式，行为不变）。"""
    target = tmp_path / "config.json"
    target.write_text("{}", encoding="utf-8")
    loaded = config.load_config(target)
    assert loaded.translate_window_style == 1
    assert loaded.translate_window_style == config.DEFAULT_TRANSLATE_WINDOW_STYLE


def test_translate_window_style_valid_values_loaded(tmp_path):
    """合法值生效：整数 2、整值浮点 2.0、字符串 "2"（设置窗口枚举控件
    以字符串落盘的历史形态，读取端需兼容）。"""
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"translate_window_style": 2}), encoding="utf-8")
    assert config.load_config(target).translate_window_style == 2
    target.write_text(json.dumps({"translate_window_style": 2.0}), encoding="utf-8")
    assert config.load_config(target).translate_window_style == 2
    target.write_text(json.dumps({"translate_window_style": "2"}), encoding="utf-8")
    assert config.load_config(target).translate_window_style == 2
    target.write_text(json.dumps({"translate_window_style": " 1.0 "}), encoding="utf-8")
    assert config.load_config(target).translate_window_style == 1
    target.write_text(json.dumps({"translate_window_style": 1}), encoding="utf-8")
    assert config.load_config(target).translate_window_style == 1


def test_translate_window_style_invalid_falls_back(tmp_path, caplog):
    """非整数 / 非 1/2 / bool 等非法值一律回退 1 并记警告日志。"""
    target = tmp_path / "config.json"
    for bad in (0, 3, -1, 1.5, "3", "abc", "2px", True, False, None, [2]):
        target.write_text(json.dumps({"translate_window_style": bad}), encoding="utf-8")
        loaded = config.load_config(target)
        assert loaded.translate_window_style == 1, f"{bad!r} 应回退默认"
        assert "translate_window_style" in caplog.text


# ------------------------------------------------------------ 流式文字填充色


def test_body_fill_color_defaults_loaded(tmp_path):
    """缺键回退默认白色（与 stream.visual.BODY_FILL_COLOR 同源）。"""
    target = tmp_path / "config.json"
    target.write_text("{}", encoding="utf-8")
    loaded = config.load_config(target)
    assert loaded.body_fill_color == "#FFFFFF"
    assert loaded.body_fill_color == config.DEFAULT_BODY_FILL_COLOR


def test_body_fill_color_valid_values_loaded(tmp_path):
    """合法十六进制生效：6 位大小写、3 位短格式、首尾空白容忍（不回写坏文件）。"""
    target = tmp_path / "config.json"
    for good, expected in (
        ("#FF8000", "#FF8000"),
        ("#ff8000", "#ff8000"),
        ("#abc", "#abc"),
        ("  #00FF7F  ", "#00FF7F"),
    ):
        target.write_text(json.dumps({"body_fill_color": good}), encoding="utf-8")
        assert config.load_config(target).body_fill_color == expected, f"{good!r}"


def test_body_fill_color_invalid_falls_back(tmp_path, caplog):
    """非字符串 / 非法颜色格式一律回退默认并记警告日志（配置问题不崩溃）。"""
    target = tmp_path / "config.json"
    for bad in ("red", "#12345", "#GGGGGG", "", "ADD8E6", 16711680, True, None, []):
        target.write_text(json.dumps({"body_fill_color": bad}), encoding="utf-8")
        loaded = config.load_config(target)
        assert loaded.body_fill_color == "#FFFFFF", f"{bad!r} 应回退默认"
        assert "body_fill_color" in caplog.text


# ---------------------------------------------------------------- AI 对话窗口


def test_chat_window_size_loaded(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps({"chat_window_width": 900, "chat_window_height": 360}),
        encoding="utf-8",
    )
    loaded = config.load_config(target)
    assert loaded.chat_window_width == 900
    assert loaded.chat_window_height == 360


def test_chat_window_size_missing_falls_back_to_stream_values(tmp_path):
    """对话窗尺寸缺省时使用流式正文窗的（配置后）值，而非硬编码默认（需求）。"""
    target = tmp_path / "config.json"
    target.write_text("{}", encoding="utf-8")
    loaded = config.load_config(target)
    assert loaded.chat_window_width == loaded.stream_window_width
    assert loaded.chat_window_height == loaded.stream_window_height
    # 用户自定义了流式正文窗尺寸：缺省的对话窗跟随该值
    target.write_text(
        json.dumps({"stream_window_width": 1200, "stream_window_height": 260}),
        encoding="utf-8",
    )
    loaded = config.load_config(target)
    assert loaded.chat_window_width == 1200
    assert loaded.chat_window_height == 260


def test_chat_window_size_invalid_falls_back_to_stream_values(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps(
            {
                "stream_window_width": 1000,
                "stream_window_height": 300,
                "chat_window_width": "wide",  # 类型不符
                "chat_window_height": 40,  # 低于下限 80
            }
        ),
        encoding="utf-8",
    )
    loaded = config.load_config(target)
    assert loaded.chat_window_width == 1000  # 回退流式正文窗配置值
    assert loaded.chat_window_height == 300


def test_invalid_json_falls_back_without_crash(tmp_path):
    target = tmp_path / "config.json"
    target.write_text("{ not valid json", encoding="utf-8")
    loaded = config.load_config(target)
    assert loaded == config.AppConfig()
    # 坏文件不应被覆盖，留待用户自行修复
    assert target.read_text(encoding="utf-8") == "{ not valid json"


def test_non_object_top_level_falls_back(tmp_path):
    target = tmp_path / "config.json"
    target.write_text("[1, 2, 3]", encoding="utf-8")
    assert config.load_config(target) == config.AppConfig()


def test_wrong_types_fall_back_per_field(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps({"auto_translate": "yes", "auto_translate_interval": -1}),
        encoding="utf-8",
    )
    loaded = config.load_config(target)
    assert loaded.auto_translate is True
    assert loaded.auto_translate_interval == 1.0


def test_bool_is_not_accepted_as_interval(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"auto_translate_interval": True}), encoding="utf-8")
    assert config.load_config(target).auto_translate_interval == 1.0


def test_tiny_interval_falls_back(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"auto_translate_interval": 0.01}), encoding="utf-8")
    assert config.load_config(target).auto_translate_interval == 1.0


def test_frozen_default_path_uses_exe_dir(tmp_path, monkeypatch):
    """PyInstaller 打包后（frozen）配置固定跟随 exe 所在目录。"""
    monkeypatch.setattr(config.sys, "frozen", True, raising=False)
    monkeypatch.setattr(config.sys, "executable", str(tmp_path / "renpy-overlay.exe"))
    assert config.default_path() == tmp_path / "config.json"


def test_unfrozen_default_path_falls_back_to_cwd(tmp_path, monkeypatch):
    """未打包且反推不到项目根（如安装到 site-packages）时回退当前工作目录。"""
    monkeypatch.setattr(config.sys, "frozen", False, raising=False)
    # 伪造包文件位置：其上级没有 pyproject.toml，只能回退 cwd
    monkeypatch.setattr(
        config, "__file__", str(tmp_path / "site-packages" / "renpy_overlay" / "config.py")
    )
    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.chdir(workdir)
    assert config.default_path() == workdir / "config.json"


# ---------------------------------------------------- 预构建翻译缓存（移植键）


def test_prebuild_defaults_loaded(tmp_path):
    """预构建 9 键的默认值（与 config.json 出厂值一致）。"""
    target = tmp_path / "config.json"
    loaded = config.load_config(target)
    assert loaded.max_concurrency == 4
    assert loaded.initial_concurrency == 1
    assert loaded.concurrency_increase_after == 6
    assert loaded.latency_guard_seconds == 15.0
    assert loaded.circuit_break_threshold == 5
    assert loaded.retries == 2
    assert loaded.include_tl_strings is True
    assert loaded.tl_langs == ()
    assert loaded.last_game_dir == ""


def test_prebuild_values_loaded(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps(
            {
                "max_concurrency": 16,
                "initial_concurrency": 2,
                "concurrency_increase_after": 10,
                "latency_guard_seconds": 20.0,
                "circuit_break_threshold": 3,
                "retries": 0,
                "include_tl_strings": False,
                "tl_langs": ["chinese", "japanese"],
                "last_game_dir": "D:/Games/Sample",
            }
        ),
        encoding="utf-8",
    )
    loaded = config.load_config(target)
    assert loaded.max_concurrency == 16
    assert loaded.initial_concurrency == 2
    assert loaded.concurrency_increase_after == 10
    assert loaded.latency_guard_seconds == 20.0
    assert loaded.circuit_break_threshold == 3
    assert loaded.retries == 0
    assert loaded.include_tl_strings is False
    assert loaded.tl_langs == ("chinese", "japanese")
    assert loaded.last_game_dir == "D:/Games/Sample"


def test_prebuild_out_of_range_falls_back(tmp_path):
    """越界回退默认：并发上限 1..64、increase_after 1..1000、
    latency_guard >= 1.0、circuit_break 1..100、retries 0..10。"""
    target = tmp_path / "config.json"
    for bad, key, default in (
        (0, "max_concurrency", 4),
        (65, "max_concurrency", 4),
        (True, "max_concurrency", 4),
        ("many", "initial_concurrency", 1),
        (0, "concurrency_increase_after", 6),
        (0.5, "latency_guard_seconds", 15.0),
        (0, "circuit_break_threshold", 5),
        (101, "circuit_break_threshold", 5),
        (-1, "retries", 2),
        (11, "retries", 2),
    ):
        target.write_text(json.dumps({key: bad}), encoding="utf-8")
        loaded = config.load_config(target)
        assert getattr(loaded, key) == default, f"{key}={bad!r} 应回退默认"


def test_tl_langs_invalid_falls_back_to_all(tmp_path):
    """tl_langs 非列表回退空元组（= 全部语言）；列表内非字符串项被剔除。"""
    target = tmp_path / "config.json"
    for bad in ("chinese", 123, True, {"a": 1}):
        target.write_text(json.dumps({"tl_langs": bad}), encoding="utf-8")
        assert config.load_config(target).tl_langs == (), f"{bad!r}"
    target.write_text(json.dumps({"tl_langs": ["zh", 3, "  ", "ja"]}), encoding="utf-8")
    assert config.load_config(target).tl_langs == ("zh", "ja")


def test_existing_keys_keep_user_values_when_prebuild_keys_added(tmp_path):
    """键冲突优先级（需求）：本项目已有键的用户取值不被预构建默认覆盖。"""
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps(
            {
                "api_base_url": "https://user.example",
                "api_timeout": 45.0,
                "auto_translate": False,
                "retries": 4,
                "tl_langs": ["russian"],
            }
        ),
        encoding="utf-8",
    )
    loaded = config.load_config(target)
    assert loaded.api_base_url == "https://user.example"
    assert loaded.api_timeout == 45.0
    assert loaded.auto_translate is False
    assert loaded.retries == 4
    assert loaded.tl_langs == ("russian",)


def test_quick_menu_anchor_diameter_loaded_and_fall_back(tmp_path):
    """快捷菜单锚点直径（需求 future_右键快捷菜单_分离）：合法值读取，
    低于下限/非数字/bool 回退默认 40（沿 _read_positive_int 同款口径）。"""
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"quick_menu_anchor_diameter": 80}), encoding="utf-8")
    assert config.load_config(target).quick_menu_anchor_diameter == 80
    for bad in (19, 0, -5, "50", None, True):
        target.write_text(json.dumps({"quick_menu_anchor_diameter": bad}), encoding="utf-8")
        loaded = config.load_config(target)
        assert loaded.quick_menu_anchor_diameter == 40, bad


def test_quick_menu_anchor_diameter_missing_means_default(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"auto_translate": True}), encoding="utf-8")
    assert config.load_config(target).quick_menu_anchor_diameter == 40


# ------------------------------------------------ 前台 API 并发与上屏仲裁


def test_foreground_api_defaults_loaded(tmp_path):
    loaded = config.load_config(tmp_path / "config.json")
    assert loaded.screenshot_api_concurrency == 3
    assert loaded.display_hold_seconds == 1.2


def test_screenshot_api_concurrency_loaded_and_fall_back(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"screenshot_api_concurrency": 8}), encoding="utf-8")
    assert config.load_config(target).screenshot_api_concurrency == 8
    for bad in (0, 9, -1, 2.5, "3", None, True):
        target.write_text(json.dumps({"screenshot_api_concurrency": bad}), encoding="utf-8")
        loaded = config.load_config(target)
        assert loaded.screenshot_api_concurrency == 3, bad


def test_display_hold_seconds_loaded_and_fall_back(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"display_hold_seconds": 0}), encoding="utf-8")
    assert config.load_config(target).display_hold_seconds == 0.0
    target.write_text(json.dumps({"display_hold_seconds": 3.5}), encoding="utf-8")
    assert config.load_config(target).display_hold_seconds == 3.5
    for bad in (-0.1, 10.1, "1.2", None, True):
        target.write_text(json.dumps({"display_hold_seconds": bad}), encoding="utf-8")
        loaded = config.load_config(target)
        assert loaded.display_hold_seconds == 1.2, bad
