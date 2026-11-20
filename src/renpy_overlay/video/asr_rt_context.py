"""实时语音识别的后台转写缓冲：识别结果不再占用正文上屏通道。

feat/api-concurrency 决议：实时识别延迟高，不作为主要识别手段；保留
开关/采集/WS 会话，但识别事件只写入本缓冲，供后续「汇总游戏信息」等
后台任务读取，不再清屏、切锚点或差分上屏。

- 线程安全：生产方（主线程队列消费）与消费方（后续后台任务）可并发；
- 有界：``max_entries`` 只保留最近 N 条定稿句，防止长时间运行膨胀；
- 不落盘、不入 asr.db（沿用防止数据库膨胀的既有决议）；
- 纯内存、无 Qt 依赖，便于离线测试（tests/test_asr_rt_context.py）。
"""

from __future__ import annotations

import threading
import time


class AsrRtContextBuffer:
    """实时识别转写环形缓冲（定稿句列表 + 当前句）。"""

    def __init__(self, max_entries: int = 200) -> None:
        self._max = max(1, int(max_entries))
        self._lock = threading.Lock()
        self._finals: list[dict] = []
        self._partial = ""
        self._updated_at = 0.0

    @property
    def max_entries(self) -> int:
        return self._max

    def reset(self) -> None:
        """开启新一轮识别时清空（不保留上一会话的上下文）。"""
        with self._lock:
            self._finals.clear()
            self._partial = ""
            self._updated_at = time.time()

    def set_partial(self, text: str) -> None:
        """更新当前句的中间结果（整句替换，与流式识别语义一致）。"""
        value = str(text or "")
        with self._lock:
            self._partial = value
            self._updated_at = time.time()

    def append_final(self, text: str, ts: float | None = None) -> None:
        """追加一条定稿句；空文本忽略，超出容量淘汰最早条目。"""
        value = str(text or "").strip()
        if not value:
            return
        entry = {"ts": time.time() if ts is None else float(ts), "text": value}
        with self._lock:
            self._finals.append(entry)
            if len(self._finals) > self._max:
                del self._finals[: len(self._finals) - self._max]
            self._partial = ""
            self._updated_at = entry["ts"]

    def snapshot(self) -> dict:
        """当前转写快照（副本；消费方不得修改内部状态）。"""
        with self._lock:
            return {
                "finals": [dict(item) for item in self._finals],
                "partial": self._partial,
                "updated_at": self._updated_at,
            }

    def drain(self) -> dict:
        """取走并清空当前缓冲（后续汇总任务批次消费用）。"""
        with self._lock:
            snapshot = {
                "finals": [dict(item) for item in self._finals],
                "partial": self._partial,
                "updated_at": self._updated_at,
            }
            self._finals.clear()
            self._partial = ""
            return snapshot
