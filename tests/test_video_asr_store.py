"""语音识别数据库（asr.db）的离线验证：建表/旧库补列、写入、读取、删除与降级。"""

from __future__ import annotations

import sqlite3

from renpy_overlay.translation_store import CACHE_DIR_NAME
from renpy_overlay.video.asr_store import DB_FILENAME, open_store


def test_open_creates_dir_and_db_with_schema(tmp_path):
    store = open_store(tmp_path)
    try:
        assert store is not None
        db_path = tmp_path / CACHE_DIR_NAME / DB_FILENAME
        assert db_path.is_file(), "应在游戏目录下创建 renpy_overlay_cache/asr.db"
        assert store.path == db_path
    finally:
        store.close()


def test_schema_matches_specification(tmp_path):
    """表结构与需求文档一致（自增主键 / blob 音频 / text 文本 / INTEGER 时长 / TEXT 译文）。"""
    store = open_store(tmp_path)
    store.close()
    connection = sqlite3.connect(tmp_path / CACHE_DIR_NAME / DB_FILENAME)
    info = connection.execute("PRAGMA table_info(asr)").fetchall()
    connection.close()
    columns = {row[1]: row[2] for row in info}
    notnull = {row[1]: bool(row[3]) for row in info}
    pk = {row[1]: row[5] for row in info if row[5]}
    assert columns == {
        "asr_id": "INTEGER",
        "audio": "BLOB",
        "text": "TEXT",
        "duration": "INTEGER",
        "translation": "TEXT",
    }
    assert notnull == {
        "asr_id": False,
        "audio": True,
        "text": True,
        "duration": True,
        "translation": True,
    }
    assert pk == {"asr_id": 1}, "asr_id 应为自增主键"


def test_insert_and_entries_roundtrip(tmp_path):
    store = open_store(tmp_path)
    try:
        first = store.insert(b"wav-bytes-1", "你好世界", 4, "Hello world")
        second = store.insert(b"wav-bytes-2", "再会", 2)  # 译文可省略（空串）
        assert first == 1 and second == 2  # 自增 asr_id
        assert store.count() == 2
        # 列表不拉取 blob：只含 (asr_id, duration, text, translation)
        assert store.entries() == [
            (1, 4, "你好世界", "Hello world"),
            (2, 2, "再会", ""),
        ]
        # 音频按需单条读取
        assert store.audio(1) == b"wav-bytes-1"
        assert store.audio(2) == b"wav-bytes-2"
        assert store.audio(999) is None
    finally:
        store.close()


def test_legacy_database_gets_translation_column(tmp_path):
    """旧版库（无 translation 列）打开时自动补列，旧记录留空且不影响读写。"""
    cache_dir = tmp_path / CACHE_DIR_NAME
    cache_dir.mkdir(parents=True)
    db_path = cache_dir / DB_FILENAME
    connection = sqlite3.connect(db_path)
    connection.execute(
        "CREATE TABLE asr (\n"
        "    asr_id INTEGER PRIMARY KEY AUTOINCREMENT,\n"
        "    audio BLOB NOT NULL,\n"
        "    text TEXT NOT NULL,\n"
        "    duration INTEGER NOT NULL\n"
        ")"
    )
    connection.execute(
        "INSERT INTO asr (audio, text, duration) VALUES (?, ?, ?)",
        (sqlite3.Binary(b"old-wav"), "旧记录", 2),
    )
    connection.commit()
    connection.close()

    store = open_store(tmp_path)
    try:
        assert store is not None, "旧库应正常打开，不得整体降级"
        assert store.entries() == [(1, 2, "旧记录", "")], "旧记录译文留空"
        new_id = store.insert(b"new-wav", "新记录", 3, "新译文")
        assert new_id == 2
        assert store.entries()[1] == (2, 3, "新记录", "新译文")
    finally:
        store.close()
    # 补列后重开不再重复迁移（幂等），旧库持久可用
    reopened = open_store(tmp_path)
    try:
        assert reopened is not None
        assert reopened.entries()[0] == (1, 2, "旧记录", "")
    finally:
        reopened.close()


def test_insert_rejects_empty_audio_or_text(tmp_path):
    store = open_store(tmp_path)
    try:
        assert store.insert(b"", "文本", 1, "译") is None
        assert store.insert(b"wav", "", 1, "译") is None
        assert store.count() == 0
    finally:
        store.close()


def test_empty_game_dir_degrades_to_none():
    assert open_store(None) is None
    assert open_store("") is None


def test_open_degrades_when_dir_uncreatable(tmp_path):
    blocker = tmp_path / "blocked"
    blocker.write_text("not a directory", encoding="utf-8")  # 文件占位 → mkdir 失败
    assert open_store(blocker) is None, "目录创建失败应降级为不入库"


def test_database_persists_across_connections(tmp_path):
    store = open_store(tmp_path)
    store.insert(b"wav", "你好", 3, "Hello")
    store.close()
    reopened = open_store(tmp_path)
    try:
        assert reopened.count() == 1, "重开后历史识别记录应保留"
        assert reopened.entries() == [(1, 3, "你好", "Hello")]
    finally:
        reopened.close()


def test_delete_removes_row_and_reports_miss(tmp_path):
    store = open_store(tmp_path)
    try:
        asr_id = store.insert(b"wav", "你好", 3, "Hello")
        assert store.delete(asr_id) is True
        assert store.delete(asr_id) is False  # 已不存在
        assert store.entries() == []
    finally:
        store.close()


def test_operations_degrade_after_write_failure(tmp_path):
    """失败后短路降级：后续操作不再尝试（不刷屏）。"""
    store = open_store(tmp_path)
    try:
        store._conn.close()  # 模拟数据库不可写
        assert store.insert(b"wav", "你好", 3, "Hello") is None
        assert store._broken is True
        assert store.entries() == []
        assert store.audio(1) is None
        assert store.delete(1) is False
        assert store.count() == -1
    finally:
        store.close()


def test_close_is_idempotent(tmp_path):
    store = open_store(tmp_path)
    store.close()
    store.close()  # 重复关闭不应抛异常
