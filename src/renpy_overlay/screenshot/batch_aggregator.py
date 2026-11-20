"""遥控批量截图的本地汇总器：并发区域回执按创建序聚合。

feat/api-concurrency：手动批量与自动化多瞄准器的区域请求可以并发返回，
但上屏必须按区域创建序、带色块、一次成型。本纯逻辑类保存当前批次的
ticket / 区域数 / 边框色，按 index 收集结果，全部到齐或看门狗超时后
返回创建序列表；缺失区域以错误占位补齐。

不含 Qt / 线程代码，便于离线测试（tests/test_batch_aggregator.py）。
"""

from __future__ import annotations


class BatchAggregator:
    """单批次区域结果聚合（同一时刻只跟踪一个 ticket）。"""

    def __init__(self) -> None:
        self._ticket: object | None = None
        self._count = 0
        self._colors: list = []
        self._results: dict[int, dict] = {}

    @property
    def current_ticket(self) -> object | None:
        return self._ticket

    @property
    def colors(self) -> list:
        return list(self._colors)

    def start(self, ticket: object, count: int, colors) -> None:
        """开启新批次（旧批次数据丢弃）。"""
        self._ticket = ticket
        self._count = max(0, int(count))
        self._colors = list(colors)
        self._results.clear()

    def add(self, ticket: object, index: int, result: dict) -> list[dict] | None:
        """加入一个区域结果；返回 None=尚未到齐，列表=已到齐（创建序）。"""
        if self._ticket is None or ticket != self._ticket:
            return None
        if index < 0 or index >= self._count:
            return None
        self._results[index] = dict(result)
        if self.is_complete(ticket):
            return self._ordered()
        return None

    def is_complete(self, ticket: object) -> bool:
        if self._ticket is None or ticket != self._ticket:
            return False
        return len(self._results) >= self._count

    def finalize_missing(self, ticket: object, error_text: str) -> list[dict] | None:
        """看门狗超时收尾：缺失 index 以错误占位补齐并返回创建序列表。"""
        if self._ticket is None or ticket != self._ticket:
            return None
        for index in range(self._count):
            if index not in self._results:
                self._results[index] = {
                    "text": None,
                    "error": error_text,
                    "original_jpeg": None,
                    "thumb_jpeg": None,
                }
        return self._ordered()

    def reset(self) -> None:
        self._ticket = None
        self._count = 0
        self._colors = []
        self._results.clear()

    def _ordered(self) -> list[dict]:
        return [self._results[index] for index in range(self._count)]
