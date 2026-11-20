"""语音识别客户端的离线验证：本地 HTTP 桩模拟 OpenAI 兼容 chat 接口。

照 test_screenshot_vision.py 模式：ThreadingHTTPServer 桩接收请求、
校验请求体（input_audio base64 / model / 思考方言字段），覆盖成功解析、
响应缺字段、空转写与连接失败。
"""

from __future__ import annotations

import base64
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from renpy_overlay import config, translator
from renpy_overlay.video import asr


class _StubHandler(BaseHTTPRequestHandler):
    received: list[dict] = []
    response_body = {"choices": [{"message": {"content": "识别出的语音文本"}}]}
    status = 200

    def log_message(self, *args):  # 静音桩服务器日志
        pass

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802 - http.server 约定
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length)
        _StubHandler.received.append(
            {"path": self.path, "headers": dict(self.headers), "body": json.loads(raw)}
        )
        self._send(self.status, self.response_body)


@pytest.fixture()
def stub_server():
    _StubHandler.received = []
    _StubHandler.response_body = {"choices": [{"message": {"content": "识别出的语音文本"}}]}
    _StubHandler.status = 200
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    yield base, _StubHandler.received
    server.shutdown()
    server.server_close()


_WAV = b"RIFF\x24\x00\x00\x00WAVEfmt fake-audio-bytes"


def test_resolve_asr_options_base_model_fixed_and_key_fallback():
    """基址/模型固定 DashScope 默认值（不回退主链路）；密钥空值回退主链路。"""
    cfg = config.AppConfig(
        api_base_url="http://127.0.0.1:1234",
        model="local-text-model",
        api_key="sk-main",
    )
    resolved = asr.resolve_asr_options(cfg)
    assert resolved == (
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "qwen3-asr-flash",
        "sk-main",
    )
    assert resolved[0] != cfg.api_base_url, "不得回退主链路纯文本端点"
    assert resolved[1] != cfg.model, "不得回退主链路纯文本模型"
    cfg = config.AppConfig(
        api_base_url="http://main:1234",
        model="main-model",
        api_key="sk-main",
        api_base_url_asr="http://asr:9999",
        model_asr="asr-model",  # 显式改写仍尊重（高级场景），错填由预检拦截
        api_key_asr="sk-asr",
    )
    assert asr.resolve_asr_options(cfg) == ("http://asr:9999", "asr-model", "sk-asr")
    cfg = config.AppConfig(api_base_url_asr="", model_asr="")
    assert asr.resolve_asr_options(cfg)[:2] == (
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "qwen3-asr-flash",
    ), "空串兜底 DashScope 固定基址/模型"


def test_asr_api_key_fallback_hint_warns_when_using_main_key_or_empty():
    """Key 回退主链路或两者都空时给出可操作提示；已单填 ASR Key 不提示。"""
    cfg = config.AppConfig(api_key_asr="sk-asr", api_key="sk-main")
    assert asr.asr_api_key_fallback_hint(cfg) is None
    cfg = config.AppConfig(api_key_asr="", api_key="sk-main")
    hint = asr.asr_api_key_fallback_hint(cfg)
    assert hint is not None and "401" in hint and "api_key_asr" in hint
    cfg = config.AppConfig(api_key_asr="", api_key="")
    hint = asr.asr_api_key_fallback_hint(cfg)
    assert hint is not None and "均为空" in hint


def test_audio_content_embeds_base64_as_data_url():
    """data 用 Data URL 而非纯 base64（防回归：DashScope compatible-mode
    把 data 当音频 URL 解析，纯 base64 会被判 URL 无效 HTTP 400，实测见
    logs/renpy_overlay_20261011_163432.log）。"""
    content = asr.audio_content(_WAV)
    assert content["type"] == "input_audio"
    assert content["input_audio"]["format"] == "wav"
    data = content["input_audio"]["data"]
    prefix = "data:audio/wav;base64,"
    assert data.startswith(prefix)
    assert base64.b64decode(data[len(prefix) :]) == _WAV


def test_is_dedicated_asr_model():
    """模型名含 asr（不区分大小写）即为专用转写模型。"""
    assert asr.is_dedicated_asr_model("qwen3-asr-flash") is True
    assert asr.is_dedicated_asr_model("Qwen-Audio-3.1-ASR-Flash") is True
    assert asr.is_dedicated_asr_model("qwen2.5-omni") is False
    assert asr.is_dedicated_asr_model("") is False
    assert asr.is_dedicated_asr_model(None) is False


def test_is_http_capable_asr_model():
    """非流式 HTTP 只接受同步可用的模型：streaming/realtime/filetrans/message 拒绝。"""
    assert asr.is_http_capable_asr_model("qwen3-asr-flash") is True
    assert asr.is_http_capable_asr_model("qwen-omni-turbo") is True
    assert asr.is_http_capable_asr_model("") is True
    assert asr.is_http_capable_asr_model("qwen-audio-3.0-asr-flash-streaming") is False
    assert asr.is_http_capable_asr_model("Qwen-Audio-3.1-ASR-Flash-Streaming") is False
    assert asr.is_http_capable_asr_model("qwen-audio-3.0-realtime-flash") is False
    assert asr.is_http_capable_asr_model("qwen3-asr-flash-filetrans") is False
    assert asr.is_http_capable_asr_model("qwen-audio-asr-message") is False


def test_asr_http_config_hint_passes_valid_workspace_http():
    """工作空间专属 HTTP 端点 + qwen3-asr-flash：预检通过（ws- 是 WorkspaceId）。"""
    base = "https://ws-bha505gf2hzpoh8l.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    assert asr.asr_http_config_hint(base, "qwen3-asr-flash") is None
    assert asr.asr_http_config_hint("https://dashscope.aliyuncs.com/compatible-mode/v1", "") is None


def test_asr_http_config_hint_rejects_streaming_model():
    """回归：流式模型走 HTTP chat/completions 会被网关判 url error（本次日志）。"""
    base = "https://ws-bha505gf2hzpoh8l.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    hint = asr.asr_http_config_hint(base, "qwen-audio-3.0-asr-flash-streaming")
    assert hint is not None
    assert "qwen3-asr-flash" in hint, "提示必须给出可直接替换的 HTTP 模型"
    assert "WebSocket" in hint


def test_asr_http_config_hint_rejects_ws_or_native_endpoint():
    """WebSocket 端点与 DashScope 原生接口地址均提前拦截并给出 HTTP 端点提示。"""
    hint = asr.asr_http_config_hint("wss://host/api-ws/v1/inference", "qwen3-asr-flash")
    assert hint is not None and "HTTP 兼容端点" in hint
    hint = asr.asr_http_config_hint("https://host/api-ws/v1/inference", "qwen3-asr-flash")
    assert hint is not None and "HTTP 兼容端点" in hint
    hint = asr.asr_http_config_hint(
        "https://host/api/v1/services/aigc/multimodal-generation/generation",
        "qwen3-asr-flash",
    )
    assert hint is not None and "compatible-mode" in hint


def test_recognize_audio_rejects_non_http_model_before_request(stub_server):
    """不在开工后才报 HTTP 400：预检失败直接抛可操作错误且不发起请求。"""
    base, received = stub_server
    with pytest.raises(translator.TranslationError, match="仅支持 WebSocket"):
        asr.recognize_audio(
            _WAV,
            base_url=base,
            timeout=5,
            model="qwen-audio-3.0-asr-flash-streaming",
        )
    assert received == [], "预检失败不得发起网络请求"


def test_recognize_audio_dedicated_asr_payload(stub_server):
    """专用 ASR 模型（如 qwen3-asr-flash）按官方形态发送：单条 user 消息
    仅含 input_audio——text 指令段与思考方言字段会被判 does not support
    this input（HTTP 400，实测 logs/renpy_overlay_20261011_165601.log）。"""
    base, received = stub_server
    result = asr.recognize_audio(
        _WAV, base_url=base, timeout=5, model="qwen3-asr-flash", api_key="sk-1"
    )
    assert result == "识别出的语音文本"
    body = received[0]["body"]
    assert body["model"] == "qwen3-asr-flash"
    assert body["stream"] is False
    content = body["messages"][0]["content"]
    assert len(content) == 1, "专用 ASR 不接受 text 指令段"
    assert content[0]["type"] == "input_audio"
    assert "temperature" not in body
    assert "enable_thinking" not in body
    assert "chat_template_kwargs" not in body
    assert "reasoning_effort" not in body


def test_recognize_audio_success_sends_input_audio(stub_server):
    """通用全模态模型（名字不含 asr）：保留指令文本段与思考方言字段。"""
    base, received = stub_server
    result = asr.recognize_audio(_WAV, base_url=base, timeout=5, model="omni", api_key="sk-1")
    assert result == "识别出的语音文本"
    request = received[0]
    assert request["path"].endswith("/chat/completions")
    assert request["headers"].get("Authorization") == "Bearer sk-1"
    body = request["body"]
    assert body["model"] == "omni"
    assert body["stream"] is False
    content = body["messages"][0]["content"]
    assert content[0]["type"] == "input_audio"
    audio_data = content[0]["input_audio"]["data"]
    assert audio_data.startswith("data:audio/wav;base64,")
    assert base64.b64decode(audio_data.split(",", 1)[1]) == _WAV
    assert content[0]["input_audio"]["format"] == "wav"
    assert "逐字转写" in content[1]["text"]
    # 思考模式方言：默认关闭时附 reasoning_effort
    assert body.get("reasoning_effort") == translator.DEFAULT_REASONING_EFFORT


def test_recognize_audio_empty_text_raises(stub_server):
    base, _received = stub_server
    _StubHandler.response_body = {"choices": [{"message": {"content": "  "}}]}
    with pytest.raises(translator.TranslationError, match="空转写"):
        asr.recognize_audio(_WAV, base_url=base, timeout=5, model="m")


def test_recognize_audio_missing_choices_raises(stub_server):
    base, _received = stub_server
    _StubHandler.response_body = {"error": {"message": "boom"}}
    with pytest.raises(translator.TranslationError, match="choices"):
        asr.recognize_audio(_WAV, base_url=base, timeout=5, model="m")


def test_recognize_audio_connection_error_is_endpoint_unavailable():
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    with pytest.raises(translator.EndpointUnavailable):
        asr.recognize_audio(_WAV, base_url=f"http://127.0.0.1:{port}", timeout=2, model="m")


def test_recognize_audio_rejects_empty_wav():
    with pytest.raises(ValueError):
        asr.recognize_audio(b"", base_url="http://127.0.0.1:1", timeout=1, model="m")
