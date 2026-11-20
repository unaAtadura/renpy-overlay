"""功能域通道（stream/api_lanes）的离线单元测试。"""

from __future__ import annotations

import threading

from renpy_overlay.stream.api_lanes import (
    DOMAIN_CHAT,
    DOMAIN_REMOTE_AUTO,
    DOMAIN_TRANSLATE,
    ApiLaneRegistry,
    LaneTicket,
)


def test_acquire_release_and_capacity():
    lanes = ApiLaneRegistry(capacities={DOMAIN_REMOTE_AUTO: 2})
    first = lanes.acquire(DOMAIN_REMOTE_AUTO)
    second = lanes.acquire(DOMAIN_REMOTE_AUTO)
    third = lanes.acquire(DOMAIN_REMOTE_AUTO)
    assert first is not None and second is not None
    assert third is None, "容量 2 已满"
    assert lanes.in_flight(DOMAIN_REMOTE_AUTO) == 2
    assert lanes.release(first) is True
    assert lanes.release(first) is False, "重复释放幂等"
    assert lanes.in_flight(DOMAIN_REMOTE_AUTO) == 1


def test_default_capacity_is_single_flight():
    lanes = ApiLaneRegistry()
    assert lanes.acquire(DOMAIN_TRANSLATE) is not None
    assert lanes.acquire(DOMAIN_TRANSLATE) is None
    assert lanes.acquire(DOMAIN_CHAT) is not None, "不同域互不阻塞"


def test_ticket_sequence_and_latest():
    lanes = ApiLaneRegistry()
    first = lanes.acquire(DOMAIN_TRANSLATE)
    assert first == LaneTicket(DOMAIN_TRANSLATE, 1)
    lanes.release(first)
    second = lanes.acquire(DOMAIN_TRANSLATE)
    assert second == LaneTicket(DOMAIN_TRANSLATE, 2)
    assert lanes.is_latest(second) is True
    assert lanes.is_latest(first) is False
    assert lanes.latest(DOMAIN_TRANSLATE) == 2


def test_abort_invalidates_late_result():
    lanes = ApiLaneRegistry()
    ticket = lanes.acquire(DOMAIN_TRANSLATE)
    assert lanes.abort(ticket) is True
    assert lanes.busy(DOMAIN_TRANSLATE) is False
    assert lanes.is_latest(ticket) is False, "中止后迟到结果必须失效"
    assert lanes.abort(ticket) is False, "重复中止幂等"


def test_abort_does_not_roll_back_newer_ticket():
    lanes = ApiLaneRegistry(capacities={DOMAIN_REMOTE_AUTO: 2})
    first = lanes.acquire(DOMAIN_REMOTE_AUTO)
    second = lanes.acquire(DOMAIN_REMOTE_AUTO)
    lanes.abort(first)
    assert lanes.is_latest(second) is True
    assert lanes.latest(DOMAIN_REMOTE_AUTO) == second.seq


def test_global_limit_blocks_all_domains():
    lanes = ApiLaneRegistry(capacities={DOMAIN_REMOTE_AUTO: 4}, global_limit=2)
    assert lanes.acquire(DOMAIN_REMOTE_AUTO) is not None
    assert lanes.acquire(DOMAIN_TRANSLATE) is not None
    assert lanes.acquire(DOMAIN_CHAT) is None, "全局上限触发"
    assert lanes.total() == 2


def test_reset_returns_active_and_invalidates():
    lanes = ApiLaneRegistry(capacities={DOMAIN_REMOTE_AUTO: 2})
    first = lanes.acquire(DOMAIN_REMOTE_AUTO)
    second = lanes.acquire(DOMAIN_TRANSLATE)
    active = lanes.reset()
    assert set(active) == {first, second}
    assert lanes.total() == 0
    assert lanes.is_latest(first) is False
    assert lanes.is_latest(second) is False


def test_thread_safe_acquire_respects_capacity():
    lanes = ApiLaneRegistry(capacities={DOMAIN_REMOTE_AUTO: 3})
    results: list[LaneTicket | None] = []
    lock = threading.Lock()

    def worker():
        ticket = lanes.acquire(DOMAIN_REMOTE_AUTO)
        with lock:
            results.append(ticket)

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(1 for item in results if item is not None) == 3
    assert lanes.in_flight(DOMAIN_REMOTE_AUTO) == 3
