"""功能域 API 通道：替代全局互斥槽的域级在途计数与 ticket 世代号。

设计目标（feat/api-concurrency）：

- 不同功能域（文本翻译 / 截图翻译 / 遥控自动化 / 对话 / 识曲 / 实时识别 /
  剪辑）各自拥有独立容量，互不阻塞；
- 同一域内仍可保留局部单飞（容量 1），用于防刷屏与抓屏时序保护；
- 每次 ``acquire`` 返回单调递增的 ``LaneTicket``，结果侧用
  :meth:`ApiLaneRegistry.is_latest` 作废同域迟到的旧结果；
- ``abort`` 除了移除在途，还会推进该域 latest，使迟到结果一定失效；
- 线程安全：剪辑窗口的 QThread worker 会跨线程 acquire/release。

纯逻辑模块，不导入 Qt / 不触网络，便于离线测试（tests/test_api_lanes.py）。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

# ---- 功能域标识（host_core 装配与各 flow 共用） --------------------------------

DOMAIN_TRANSLATE = "translate"  # 文本翻译（单击/自动/Menu 选项）
DOMAIN_SCREENSHOT = "screenshot"  # 手动单区域截图翻译
DOMAIN_SCREENSHOT_BATCH = "screenshot_batch"  # 手动批量截图（批次整体占 1）
DOMAIN_REMOTE_AUTO = "remote_auto"  # 遥控自动化（单/多瞄准器）
DOMAIN_CHAT = "chat"  # AI 对话发送与 OCR
DOMAIN_SONG = "song"  # 听歌识曲
DOMAIN_ASR_RT = "asr_rt"  # 实时语音识别会话生命周期
DOMAIN_CLIP = "clip"  # 视频剪辑字幕 / 一键字幕 / 切片 ASR

#: 未显式配置容量的域默认单飞
DEFAULT_DOMAIN_CAPACITY = 1


@dataclass(frozen=True, slots=True)
class LaneTicket:
    """一次域内请求的凭证（不可变、可哈希，可直接作为 dict key）。"""

    domain: str
    seq: int


class ApiLaneRegistry:
    """域级在途计数 + ticket 世代号（线程安全）。

    ``capacities`` 只覆盖需要并发的域（如 remote_auto），其余域默认容量 1。
    ``global_limit`` 是防失控的总在途上限（正常运行不会触发；触发时
    ``acquire`` 返回 None，入口按忙碌处理并记日志）。
    """

    def __init__(
        self,
        capacities: dict[str, int] | None = None,
        global_limit: int = 12,
    ) -> None:
        self._lock = threading.Lock()
        self._capacities = {
            str(domain): max(1, int(capacity)) for domain, capacity in (capacities or {}).items()
        }
        self._global_limit = max(1, int(global_limit))
        self._in_flight: dict[str, set[int]] = {}
        self._latest: dict[str, int] = {}

    # ---- 内部（调用方须持锁） ------------------------------------------------

    def _capacity_locked(self, domain: str) -> int:
        return self._capacities.get(domain, DEFAULT_DOMAIN_CAPACITY)

    def _total_locked(self) -> int:
        return sum(len(seqs) for seqs in self._in_flight.values())

    # ---- 获取 / 释放 ---------------------------------------------------------

    def acquire(self, domain: str) -> LaneTicket | None:
        """占用一个域内槽位；容量或全局上限已满时返回 None。"""
        with self._lock:
            seqs = self._in_flight.setdefault(domain, set())
            if len(seqs) >= self._capacity_locked(domain):
                return None
            if self._total_locked() >= self._global_limit:
                return None
            seq = self._latest.get(domain, 0) + 1
            self._latest[domain] = seq
            seqs.add(seq)
            return LaneTicket(domain, seq)

    def release(self, ticket: LaneTicket) -> bool:
        """正常完成释放；未在途（重复释放/已 abort）返回 False。"""
        with self._lock:
            seqs = self._in_flight.get(ticket.domain)
            if not seqs or ticket.seq not in seqs:
                return False
            seqs.discard(ticket.seq)
            return True

    def abort(self, ticket: LaneTicket) -> bool:
        """中止：移除在途并推进 latest，使该 ticket 的迟到结果失效。"""
        with self._lock:
            seqs = self._in_flight.get(ticket.domain)
            existed = bool(seqs and ticket.seq in seqs)
            if seqs:
                seqs.discard(ticket.seq)
            if self._latest.get(ticket.domain, 0) == ticket.seq:
                self._latest[ticket.domain] = ticket.seq + 1
            return existed

    def reset(self) -> list[LaneTicket]:
        """清空全部在途并推进各域 latest；返回被清掉的 ticket（退出收尾用）。"""
        with self._lock:
            tickets = [
                LaneTicket(domain, seq)
                for domain, seqs in self._in_flight.items()
                for seq in sorted(seqs)
            ]
            for domain, seqs in self._in_flight.items():
                if seqs:
                    self._latest[domain] = max(self._latest.get(domain, 0), max(seqs)) + 1
            self._in_flight.clear()
            return tickets

    # ---- 查询 ---------------------------------------------------------------

    def busy(self, domain: str) -> bool:
        with self._lock:
            return bool(self._in_flight.get(domain))

    def in_flight(self, domain: str) -> int:
        with self._lock:
            return len(self._in_flight.get(domain, ()))

    def total(self) -> int:
        with self._lock:
            return self._total_locked()

    def latest(self, domain: str) -> int:
        with self._lock:
            return self._latest.get(domain, 0)

    def is_latest(self, ticket: LaneTicket) -> bool:
        with self._lock:
            return self._latest.get(ticket.domain, 0) == ticket.seq

    def active(self) -> list[LaneTicket]:
        with self._lock:
            return [
                LaneTicket(domain, seq)
                for domain, seqs in self._in_flight.items()
                for seq in sorted(seqs)
            ]
