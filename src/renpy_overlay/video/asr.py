"""语音识别客户端：OpenAI 兼容 chat/completions + input_audio（qwen-omni 形态）。

选型（需求确认）：与视觉/文本链路同构的 ``chat/completions`` 请求体，音频
以 ``input_audio`` base64 内嵌（全模态 chat 模型形态），而非独立
``/audio/transcriptions`` 端点。

与 :mod:`renpy_overlay.screenshot.vision` 同风格：只依赖标准库 ``urllib``、
不含任何线程 / GUI 逻辑，请求由调用方后台线程执行。三键配置
（``api_base_url_asr`` / ``model_asr`` / ``api_key_asr``）空值回退主链路
（:func:`resolve_asr_options`），无备选模型（需求）。空结果 / 响应缺字段抛
:class:`TranslationError`；连接失败/超时抛 :class:`EndpointUnavailable`。
"""

from __future__ import annotations

import base64
import logging
from urllib.parse import urlparse

from ..config import DEFAULT_API_BASE_URL_ASR, DEFAULT_MODEL_ASR
from ..translator import (
    DEFAULT_BASE_URL,
    DEFAULT_REASONING_EFFORT,
    DEFAULT_TIMEOUT,
    EndpointUnavailable,
    TranslationError,
    _api_url,
    _request_json,
)

logger = logging.getLogger("renpy_overlay.video.asr")

__all__ = [
    "DEFAULT_INSTRUCTION",
    "EndpointUnavailable",
    "TranslationError",
    "asr_api_key_fallback_hint",
    "asr_http_config_hint",
    "audio_content",
    "is_dedicated_asr_model",
    "is_http_capable_asr_model",
    "recognize_audio",
    "resolve_asr_options",
]

#: 转写指令：只输出语音文本本身（需求：识别结果直接上屏）
DEFAULT_INSTRUCTION = (
    "请把这段音频中的语音内容逐字转写为文本。只输出转写文本本身，不要解释，不要引号。"
)


def resolve_asr_options(app_config) -> tuple[str, str, str]:
    """ASR 三键解析（纯函数，离线测试用）：基址/模型固定，密钥可回退主链路。

    基址固定为 :data:`config.DEFAULT_API_BASE_URL_ASR`（DashScope
    compatible-mode），模型固定为 :data:`config.DEFAULT_MODEL_ASR`
    （``qwen3-asr-flash``）：两者缺键/空串已由 ``load_config`` 回退固定值，
    此处 ``or`` 仅兜底手工构造的 AppConfig。**不再回退主链路
    ``api_base_url`` / ``model``**——主链路通常是纯文本模型（如本地 LM
    Studio），回退后必然无法识别音频，只会得到难懂的报错。

    ``api_key_asr`` 为空时仍回退主链路 ``api_key``；调用方应经
    :func:`asr_api_key_fallback_hint` 在入口提示 Key 归属风险。
    """
    return (
        app_config.api_base_url_asr or DEFAULT_API_BASE_URL_ASR,
        app_config.model_asr or DEFAULT_MODEL_ASR,
        app_config.api_key_asr or app_config.api_key,
    )


def asr_api_key_fallback_hint(app_config) -> str | None:
    """未单独配置 ASR Key 时的可操作提示（纯函数）；已配置返回 None。

    ``api_key_asr`` 留空会回退主链路 ``api_key``：若主链路是 DeepSeek /
    本地服务等非 DashScope Key，请求会返回 401（不能静默）；两者都空时
    DashScope 同样无法鉴权，一并明确提示。
    """
    asr_key = str(getattr(app_config, "api_key_asr", "") or "").strip()
    if asr_key:
        return None
    main_key = str(getattr(app_config, "api_key", "") or "").strip()
    if main_key:
        return (
            "未单独配置 api_key_asr，已回退主链路 api_key；若该 Key 不属于 "
            "DashScope，识别将返回 401，请在设置中填写 DashScope API Key"
        )
    return "api_key_asr 与主链路 api_key 均为空；DashScope 需要 API Key，请在设置中填写 api_key_asr"


def is_dedicated_asr_model(model: str) -> bool:
    """是否专用语音识别模型（纯函数，离线测试用）：模型名含 asr 不区分大小写。

    专用 ASR 模型（如 qwen3-asr-flash / qwen-audio-3.x-asr-flash）只接受
    单条 user 消息且 content 仅含 input_audio 段——text 指令段与思考方言
    字段会被判 "The dedicated task `asr` does not support this input"
    （HTTP 400，实测 logs/renpy_overlay_20261011_165601.log）；通用全模态
    模型（qwen-omni 系）则按标准多模态形态发送指令文本。
    """
    return "asr" in (model or "").lower()


#: 仅支持 WebSocket / 异步链路的模型名标记（不能用于非流式 HTTP chat）
_NON_HTTP_MODEL_MARKERS = ("-streaming", "-realtime", "-filetrans", "-message")


def is_http_capable_asr_model(model: str) -> bool:
    """模型是否可用于非流式 HTTP ``chat/completions``（纯函数）。

    百炼 Qwen-ASR 中 ``qwen3-asr-flash`` 同时支持 OpenAI 兼容同步调用；
    ``*-streaming`` / ``*-realtime`` 为实时 WebSocket 链路，``*-message``
    为 AOQ/WebSocket 链路，``*-filetrans`` 为异步文件转写——它们发给 HTTP
    ``chat/completions`` 会被网关判为模型与端点不匹配（HTTP 400
    "url error, please check url"，实测见
    logs/renpy_overlay_20261119_224834.log）。
    """
    lowered = (model or "").lower()
    return not any(marker in lowered for marker in _NON_HTTP_MODEL_MARKERS)


def asr_http_config_hint(base_url: str, model: str) -> str | None:
    """非实时 HTTP 识别的配置形态预检（纯函数）：返回可操作提示，None=通过。

    只拦截确定不兼容的形态（WebSocket 端点 / 实时或异步专用模型），
    不改变请求组装与降级语义；调用方在发起请求前打日志并中止，避免
    用户只看到原始 HTTP 400。
    """
    base = str(base_url or "")
    parsed = urlparse(base)
    if parsed.scheme in ("ws", "wss") or "/api-ws/" in base:
        return (
            "api_base_url_asr 是 WebSocket 实时端点，非实时识别需要 HTTP 兼容端点"
            "（如 https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1）"
        )
    if "/api/v1/services/" in base:
        return (
            "api_base_url_asr 是 DashScope 原生接口地址，非实时识别需要兼容模式端点"
            "（.../compatible-mode/v1）"
        )
    if not is_http_capable_asr_model(model):
        return (
            f"model_asr={model!r} 仅支持 WebSocket/异步链路，不能用于 HTTP "
            "chat/completions；请改用 qwen3-asr-flash（实时识别/一键字幕仍用 "
            "model_asr_rt 的流式模型）"
        )
    return None


def audio_content(wav_bytes: bytes, audio_format: str = "wav") -> dict:
    """构造 ``input_audio`` 消息段（纯函数）：wav 字节 → Data URL 内嵌。

    ``data`` 必须用 Data URL（``data:audio/<fmt>;base64,<b64>``）而非纯
    base64：DashScope compatible-mode（qwen3-asr-flash 等）把 data 当音频
    URL 解析，纯 base64 会被判 "The provided URL does not appear to be
    valid"（HTTP 400，实测 logs/renpy_overlay_20261011_163432.log）；
    Data URL 形式是官方文档给出的本地文件标准传法，OpenAI 兼容后端普遍
    接受。
    """
    encoded = base64.b64encode(wav_bytes).decode("ascii")
    return {
        "type": "input_audio",
        "input_audio": {
            "data": f"data:audio/{audio_format};base64,{encoded}",
            "format": audio_format,
        },
    }


def recognize_audio(
    wav_bytes: bytes,
    *,
    base_url: str = DEFAULT_BASE_URL,
    timeout: float = DEFAULT_TIMEOUT,
    model: str = "",
    api_key: str = "",
    enable_thinking: bool = False,
    reasoning_effort: str = DEFAULT_REASONING_EFFORT,
    instruction: str = DEFAULT_INSTRUCTION,
) -> str:
    """把 wav 音频发给全模态模型转写，返回语音文本。

    请求体结构与 vision 链路同构（``chat/completions``，非流式）；思考模式
    方言与 ``translator._chat_payload`` 一致（``enable_thinking`` +
    ``chat_template_kwargs``，未开启思考时附 ``reasoning_effort``）。
    """
    if not wav_bytes:
        raise ValueError("没有可识别的音频数据")
    # 配置形态预检：WS 端点 / 实时或异步专用模型发 HTTP chat 必被网关
    # 判为 url error（HTTP 400），提前报可操作错误而非发起无效请求。
    hint = asr_http_config_hint(base_url, model)
    if hint is not None:
        raise TranslationError(hint)
    # 专用 ASR 模型按官方形态发送：单条 user 消息仅含 input_audio（无指令
    # 文本段、无思考方言字段）；通用全模态模型保持标准多模态形态。
    dedicated = is_dedicated_asr_model(model)
    content: list[dict] = [audio_content(wav_bytes)]
    if not dedicated:
        content.append({"type": "text", "text": instruction})
    payload = {
        "messages": [
            {
                "role": "user",
                "content": content,
            }
        ],
        "stream": False,
    }
    if not dedicated:
        payload["temperature"] = 0
        payload["enable_thinking"] = bool(enable_thinking)
        payload["chat_template_kwargs"] = {"enable_thinking": bool(enable_thinking)}
        if not enable_thinking and reasoning_effort:
            payload["reasoning_effort"] = reasoning_effort
    if model:
        payload["model"] = model
    logger.info(
        "发起语音识别请求（model=%s，音频 %d 字节，%s）",
        model or "<未指定>",
        len(wav_bytes),
        "专用 ASR 形态" if dedicated else "通用多模态形态",
    )
    data = _request_json(_api_url(base_url, "/chat/completions"), payload, timeout, api_key)
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise TranslationError(f"响应缺少 choices[0].message.content：{str(data)[:200]}") from exc
    result = str(content or "").strip()
    if not result:
        raise TranslationError("模型返回了空转写文本")
    logger.info("语音识别完成（文本 %d 字）", len(result))
    return result
