"""批量截图区域结果汇总器（screenshot/batch_aggregator）的离线单元测试。"""

from __future__ import annotations

from renpy_overlay.screenshot.batch_aggregator import BatchAggregator

TICKET = object()


def _result(text: str | None = None, error: str | None = None) -> dict:
    return {
        "text": text,
        "error": error,
        "original_jpeg": b"j" if text else None,
        "thumb_jpeg": b"t" if text else None,
    }


def test_out_of_order_results_return_creation_order():
    aggregator = BatchAggregator()
    aggregator.start(TICKET, 3, ["RED", "BLUE", "GREEN"])
    assert aggregator.add(TICKET, 2, _result("丙")) is None
    assert aggregator.add(TICKET, 0, _result("甲")) is None
    results = aggregator.add(TICKET, 1, _result("乙"))
    assert results is not None
    assert [item["text"] for item in results] == ["甲", "乙", "丙"]
    assert aggregator.colors == ["RED", "BLUE", "GREEN"]


def test_duplicate_index_overwrites_and_still_completes():
    aggregator = BatchAggregator()
    aggregator.start(TICKET, 2, ["RED", "BLUE"])
    aggregator.add(TICKET, 0, _result("旧"))
    aggregator.add(TICKET, 0, _result("新"))
    results = aggregator.add(TICKET, 1, _result("乙"))
    assert results is not None
    assert results[0]["text"] == "新"


def test_mismatched_ticket_or_index_is_ignored():
    aggregator = BatchAggregator()
    aggregator.start(TICKET, 2, ["RED", "BLUE"])
    other = object()
    assert aggregator.add(other, 0, _result("别的批次")) is None
    assert aggregator.add(TICKET, -1, _result("越界")) is None
    assert aggregator.add(TICKET, 9, _result("越界")) is None
    assert aggregator.is_complete(TICKET) is False


def test_finalize_missing_fills_error_placeholders():
    aggregator = BatchAggregator()
    aggregator.start(TICKET, 3, ["RED", "BLUE", "GREEN"])
    aggregator.add(TICKET, 1, _result("乙"))
    results = aggregator.finalize_missing(TICKET, "请求超时")
    assert results is not None
    assert results[0]["error"] == "请求超时"
    assert results[1]["text"] == "乙"
    assert results[2]["error"] == "请求超时"


def test_finalize_missing_after_reset_is_noop():
    aggregator = BatchAggregator()
    aggregator.start(TICKET, 2, ["RED", "BLUE"])
    aggregator.reset()
    assert aggregator.finalize_missing(TICKET, "请求超时") is None
    assert aggregator.current_ticket is None
