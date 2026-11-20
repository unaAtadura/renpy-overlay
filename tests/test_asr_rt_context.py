"""实时语音识别后台转写缓冲与宿主事件接线的离线验证。"""

from __future__ import annotations

import threading
from types import SimpleNamespace

from renpy_overlay.stream.video_flow import VideoFlowMixin
from renpy_overlay.video.asr_rt_context import AsrRtContextBuffer


def test_append_final_and_partial_snapshot():
    buffer = AsrRtContextBuffer()
    buffer.set_partial("正在说")
    assert buffer.snapshot()["partial"] == "正在说"

    buffer.append_final("第一句。", ts=100.0)
    snapshot = buffer.snapshot()
    assert snapshot["finals"] == [{"ts": 100.0, "text": "第一句。"}]
    assert snapshot["partial"] == "", "定稿后当前句清空"
    assert snapshot["updated_at"] == 100.0

    buffer.set_partial("第二句")
    buffer.append_final("第二句。")
    assert [item["text"] for item in buffer.snapshot()["finals"]] == [
        "第一句。",
        "第二句。",
    ]


def test_empty_final_and_reset():
    buffer = AsrRtContextBuffer()
    buffer.append_final("   ")
    assert buffer.snapshot()["finals"] == []
    buffer.append_final("有内容")
    buffer.set_partial("半句")
    buffer.reset()
    snapshot = buffer.snapshot()
    assert snapshot["finals"] == []
    assert snapshot["partial"] == ""


def test_capacity_keeps_latest_entries():
    buffer = AsrRtContextBuffer(max_entries=3)
    for index in range(6):
        buffer.append_final(f"句{index}", ts=float(index))
    texts = [item["text"] for item in buffer.snapshot()["finals"]]
    assert texts == ["句3", "句4", "句5"], "超出容量淘汰最早条目"


def test_drain_returns_and_clears():
    buffer = AsrRtContextBuffer()
    buffer.append_final("甲")
    buffer.set_partial("乙")
    drained = buffer.drain()
    assert drained["finals"][0]["text"] == "甲"
    assert drained["partial"] == "乙"
    assert buffer.snapshot()["finals"] == []
    assert buffer.snapshot()["partial"] == ""


def test_concurrent_appends_are_thread_safe_and_bounded():
    buffer = AsrRtContextBuffer(max_entries=50)

    def writer(prefix: str) -> None:
        for index in range(40):
            buffer.append_final(f"{prefix}{index}")

    threads = [threading.Thread(target=writer, args=(f"t{n}-",)) for n in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    snapshot = buffer.snapshot()
    assert len(snapshot["finals"]) == 50, "并发写入不越界、不丢结构"
    assert all(item["text"] for item in snapshot["finals"])


class _AsrHost(VideoFlowMixin):
    """实时识别事件接线 stub：正文窗置 None，若被触碰即失败。"""

    def __init__(self) -> None:
        self._closed = False
        self._asr_rt = SimpleNamespace(enabled=True)
        self._asr_rt_context = AsrRtContextBuffer()
        self._body_window = None
        self.titles: list[str] = []

    def _update_title(self, text: str) -> None:
        self.titles.append(text)


def test_host_events_only_write_background_buffer():
    host = _AsrHost()
    VideoFlowMixin._handle_asr_rt_delta(host, {"text": "正在说"})
    assert host._asr_rt_context.snapshot()["partial"] == "正在说"

    VideoFlowMixin._handle_asr_rt_completed(host, {"text": "定稿句。"})
    snapshot = host._asr_rt_context.snapshot()
    assert snapshot["finals"][0]["text"] == "定稿句。"
    assert snapshot["partial"] == ""
    assert host._body_window is None, "识别结果不得触碰正文窗"
    assert host.titles == [], "识别事件不更新标题"


def test_disabled_events_are_ignored():
    host = _AsrHost()
    host._asr_rt.enabled = False
    VideoFlowMixin._handle_asr_rt_completed(host, {"text": "迟到句。"})
    assert host._asr_rt_context.snapshot()["finals"] == []


def test_state_callback_resets_buffer_on_enable_only():
    host = _AsrHost()
    host._asr_rt_context.append_final("旧会话")
    VideoFlowMixin._on_asr_rt_state(host, True)
    assert host._asr_rt_context.snapshot()["finals"] == [], "开启新会话清空缓冲"

    host._asr_rt_context.append_final("本次会话")
    VideoFlowMixin._on_asr_rt_state(host, False)
    assert host._asr_rt_context.snapshot()["finals"][0]["text"] == "本次会话", "关闭保留已转写内容"
