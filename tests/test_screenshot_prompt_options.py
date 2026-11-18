"""截图提示词配置的传导验证：配置值经共享 helper 进入两条截图链路。

离线约定：不构造 Qt 窗口，仅以最小宿主桩实例化 Mixin，直接校验
``_vision_prompt_options`` 的取值与两处调用点的结构性约束。
"""

from __future__ import annotations

import inspect

from renpy_overlay.stream.screenshot_flow import ScreenshotFlowMixin


class _Host(ScreenshotFlowMixin):
    """最小宿主：Mixin 只依赖 ``_config``（本组用例范围内）。"""

    def __init__(self, config) -> None:
        self._config = config


class _Config:
    screenshot_prompt = "Translate into English."
    screenshot_retry_prompt = "Output English only."
    screenshot_verify_translation = False


def test_vision_prompt_options_follow_config():
    options = _Host(_Config())._vision_prompt_options()
    assert options == {
        "instruction": "Translate into English.",
        "retry_instruction": "Output English only.",
        "verify": False,
    }


def test_both_screenshot_chains_use_shared_prompt_options():
    """手动抓屏与遥控自动化两条 api_options 必须共用同一 helper（防只改一处）。"""
    source = inspect.getsource(ScreenshotFlowMixin)
    assert source.count("**self._vision_prompt_options()") == 2
