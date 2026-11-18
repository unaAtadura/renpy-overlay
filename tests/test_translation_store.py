"""翻译数据库（SQLite 持久化）的离线验证：增量写入、覆盖、命中与降级。"""

from __future__ import annotations

import sqlite3

from renpy_overlay.translation_cache import (
    choice_translation_text,
    hash_original,
    make_hash_func,
    translation_profile_id,
)
from renpy_overlay.translation_store import CACHE_DIR_NAME, DB_FILENAME, open_store
from renpy_overlay.translator import DEFAULT_SYSTEM_PROMPT


def test_open_creates_dir_and_db(tmp_path):
    store = open_store(tmp_path)
    try:
        assert store is not None
        db_path = tmp_path / CACHE_DIR_NAME / DB_FILENAME
        assert db_path.is_file(), "应在游戏目录下创建 renpy_overlay_cache/translations.db"
        assert store.path == db_path
    finally:
        store.close()


def test_put_get_roundtrip_and_persistence(tmp_path):
    store = open_store(tmp_path)
    assert store.put("Hello", "你好") is True
    assert store.get("Hello") == "你好"
    assert store.get("未翻译过") is None
    store.close()
    # 重新打开（模拟进程重启）：历史记录仍在
    reopened = open_store(tmp_path)
    try:
        assert reopened.get("Hello") == "你好", "重启后数据库记录应保留"
    finally:
        reopened.close()


def test_set_hash_func_keeps_old_rows_and_switches_keys(tmp_path):
    """profile 变更：新键写入新行，旧 profile 的历史条目保留（切回仍可命中）。"""
    store = open_store(tmp_path)
    try:
        store.put("Hello", "你好")
        store.set_hash_func(make_hash_func("p1"))
        assert store.get("Hello") is None  # 旧键不再命中
        store.put("Hello", "Hello-en")
        assert store.get("Hello") == "Hello-en"
        store.set_hash_func(hash_original)
        assert store.get("Hello") == "你好"  # 默认 profile 的旧条目仍在
        assert store.count() == 2  # 两个 profile 共存
    finally:
        store.close()


def test_prebuild_and_runtime_share_profile_keys(tmp_path):
    """预构建与运行时注入同一 profile 哈希：写入后可直接互命中。"""
    profile = translation_profile_id("CUSTOM PROMPT", DEFAULT_SYSTEM_PROMPT)
    writer = open_store(tmp_path, hash_func=make_hash_func(profile))
    writer.put("Hello", "Hello-en")
    writer.close()
    reader = open_store(tmp_path, hash_func=make_hash_func(profile))
    try:
        assert reader.get("Hello") == "Hello-en"
    finally:
        reader.close()


def test_put_overwrites_same_original(tmp_path):
    store = open_store(tmp_path)
    try:
        store.put("Hello", "你好")
        store.put("Hello", "您好")  # 覆盖同一原文
        assert store.get("Hello") == "您好"
        assert store.count() == 1, "覆盖不应产生新行"
    finally:
        store.close()


def test_incremental_rows_are_appended(tmp_path):
    store = open_store(tmp_path)
    try:
        store.put("A", "译A")
        store.put("B", "译B")
        assert store.get("A") == "译A"
        assert store.get("B") == "译B"
        assert store.count() == 2
    finally:
        store.close()


def test_same_hash_multiple_originals_coexist(tmp_path):
    # 注入固定哈希模拟碰撞：不同原文共存（复合主键 (hash, original)）
    store = open_store(tmp_path, hash_func=lambda _text: "same-key")
    try:
        assert store.put("原文A", "译文A") is True
        assert store.put("原文B", "译文B") is True
        assert store.get("原文A") == "译文A"
        assert store.get("原文B") == "译文B"
        assert store.count() == 2, "同哈希不同原文应各占一行"
        assert store.get("原文C") is None
    finally:
        store.close()


def test_legacy_single_pk_database_is_migrated(tmp_path):
    cache_dir = tmp_path / CACHE_DIR_NAME
    cache_dir.mkdir()
    db_path = cache_dir / DB_FILENAME
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE translations ("
        "hash TEXT PRIMARY KEY, original TEXT NOT NULL, translated TEXT NOT NULL)"
    )
    conn.execute(
        "INSERT INTO translations (hash, original, translated) VALUES (?, ?, ?)",
        (hash_original("Hello"), "Hello", "你好"),
    )
    conn.commit()
    conn.close()

    store = open_store(tmp_path)
    try:
        assert store is not None
        assert store.get("Hello") == "你好", "迁移后旧记录应保留"
        assert store.put("Hello", "您好") is True  # 新结构可正常写入
        assert store.get("Hello") == "您好"
        assert store.count() == 1
    finally:
        store.close()


def test_missing_game_dir_returns_none():
    assert open_store(None) is None
    assert open_store("") is None


def test_open_degrades_when_dir_uncreatable(tmp_path):
    blocker = tmp_path / "blocked"
    blocker.write_text("not a directory", encoding="utf-8")  # 文件占位 → mkdir 失败
    assert open_store(blocker) is None, "目录创建失败应降级为仅内存缓存"


def test_close_is_idempotent(tmp_path):
    store = open_store(tmp_path)
    store.close()
    store.close()  # 重复关闭不应抛异常


# ---------------------------------------------------------------- 历史浏览（entries/delete）


def test_entries_lists_all_records_in_insertion_order(tmp_path):
    store = open_store(tmp_path)
    try:
        store.put("B 原文", "译B")
        store.put("A 原文", "译A")
        entries = store.entries()
        assert [row[1] for row in entries] == ["B 原文", "A 原文"]  # 写入顺序（rowid）
        assert [row[2] for row in entries] == ["译B", "译A"]
        assert all(row[0] for row in entries)  # 分桶哈希键非空
    finally:
        store.close()


def test_delete_removes_only_target_pair_and_keeps_bucket_siblings(tmp_path):
    # 分桶语义：仅删除选中的一组 (hash, original)，同桶内其它原文的记录保留
    store = open_store(tmp_path, hash_func=lambda _text: "same-key")
    try:
        store.put("原文A", "译文A")
        store.put("原文B", "译文B")
        assert store.delete("原文A") is True
        assert store.get("原文A") is None
        assert store.get("原文B") == "译文B", "同桶内其它原文的记录不受影响"
        assert [row[1] for row in store.entries()] == ["原文B"]
        assert store.delete("原文A") is False  # 未命中
        assert store.delete("") is False  # 空原文直接拒绝
    finally:
        store.close()


def test_delete_last_record_empties_the_bucket(tmp_path):
    # 桶空才删整个条目：删除桶内唯一记录后，不再有任何该桶的行
    store = open_store(tmp_path, hash_func=lambda _text: "solo-key")
    try:
        store.put("唯一原文", "唯一译文")
        assert store.delete("唯一原文") is True
        assert store.entries() == []
        assert store.count() == 0
    finally:
        store.close()


# ---- 预构建并发扩展：进程级写锁与连接参数 ------------------------------------


def test_write_lock_serializes_concurrent_puts(tmp_path):
    """双线程双连接并发写：写锁保证串行落库，无交叉异常、行数正确。"""
    import threading

    store_a = open_store(tmp_path)
    store_b = open_store(tmp_path)
    try:
        errors: list[Exception] = []

        def worker(store, prefix: str) -> None:
            try:
                for i in range(50):
                    assert store.put(f"{prefix}{i}", "译") is True
            except Exception as exc:  # pragma: no cover - 失败时收集诊断
                errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=(store_a, "a")),
            threading.Thread(target=worker, args=(store_b, "b")),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert errors == []
        assert store_a.count() == 100, "两连接各写 50 条应全部落库"
        assert store_a.get("a0") == "译" and store_b.get("b49") == "译"
    finally:
        store_a.close()
        store_b.close()


def test_open_store_sets_busy_timeout(tmp_path):
    """预构建与前台双连接并发：连接应带 busy_timeout 兜底。"""
    store = open_store(tmp_path)
    try:
        timeout = store._conn.execute("PRAGMA busy_timeout").fetchone()[0]
        assert timeout == 5000
    finally:
        store.close()


def test_choice_translation_text_reexport_equivalent():
    """选项拼接函数迁入 translation_cache 后与 stream_window 再导出同源。"""
    from renpy_overlay.stream_window import choice_translation_text as via_window

    items = ["A", "B"]
    assert via_window(items) == choice_translation_text(items) == "1. A\n2. B"


# ---- 预构建移植扩展：判存（has）与三链路并发写 --------------------------------


def test_has_reports_presence_and_absence(tmp_path):
    store = open_store(tmp_path)
    try:
        assert store.has("Hello") is False
        store.put("Hello", "你好")
        assert store.has("Hello") is True
        assert store.has("未翻译过") is False
        assert store.has("") is True  # 空原文直接视为已存在（无需翻译）
    finally:
        store.close()


def test_has_returns_true_when_degraded(tmp_path):
    store = open_store(tmp_path)
    try:
        store._broken = True  # 模拟写入降级后的短路状态
        assert store.has("任意原文") is True, "降级后应视为已存在，避免无意义翻译请求"
    finally:
        store.close()


def test_db_path_for_layout(tmp_path):
    from renpy_overlay.translation_store import db_path_for

    assert db_path_for(tmp_path) == tmp_path / CACHE_DIR_NAME / DB_FILENAME


def test_three_write_chains_concurrent_puts(tmp_path):
    """三链路并发写（前台翻译连接 + 预构建线程池共享连接）不丢数据。

    复刻移植后真实写库拓扑：主线程前台连接逐条写、预构建两个工作线程
    共享同一独立连接并发写；进程级写锁串行化 + busy_timeout 兑底，
    全部条目落库且无 sqlite3 异常。
    """
    import threading

    store_front = open_store(tmp_path)  # 前台（主线程）连接
    store_prebuild = open_store(tmp_path)  # 预构建工作线程池共享连接
    try:
        errors: list[Exception] = []

        def front_writer() -> None:
            try:
                for i in range(40):
                    assert store_front.put(f"front{i}", "译") is True
            except Exception as exc:  # pragma: no cover - 失败时收集诊断
                errors.append(exc)

        def pool_writer(prefix: str) -> None:
            try:
                for i in range(40):
                    assert store_prebuild.put(f"{prefix}{i}", "译") is True
                    assert isinstance(store_prebuild.has(f"{prefix}{i}"), bool)
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [
            threading.Thread(target=front_writer),
            threading.Thread(target=pool_writer, args=("pb1",)),
            threading.Thread(target=pool_writer, args=("pb2",)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert errors == []
        assert store_front.count() == 120, "三条链路共 120 条应全部落库"
    finally:
        store_front.close()
        store_prebuild.close()
