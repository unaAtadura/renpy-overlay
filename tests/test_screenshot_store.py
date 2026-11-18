"""截图数据库的离线验证：建库、插入、时间戳范围、升序列表与降级。

experiment 精确哈希语义：签名缓存命中为 SQL ``signature = ?`` 精确匹配
（32 字节 SHA-256 digest）；旧感知签名行（512 字节）与新 digest 长度天然
不同、永不互命中；region_mean 预筛列为遗留列，新行填 0、不再参与查询。
"""

from __future__ import annotations

import random

from renpy_overlay.screenshot.remote_automation import region_means
from renpy_overlay.screenshot.store import open_store


def _insert(store, ts: int, text: str = "译文") -> int:
    record_id = store.insert(
        ts=ts,
        ocr_text=text,
        img_original=b"original-" + str(ts).encode(),
        img_thumbnail=b"thumb-" + str(ts).encode(),
    )
    assert record_id is not None
    return record_id


def test_signature_profile_first_record_keeps_existing_cache(tmp_path):
    """首次记录 profile（无 meta）不得清空旧库：升级后默认配置缓存继续命中。"""
    store = open_store(str(tmp_path))
    assert store.put_signature(_digest(1), "旧缓存", None, None, None) is True
    assert store.ensure_signature_profile("") == 0
    assert store.signature_cache_count() == 1
    assert store.ensure_signature_profile("") == 0  # 相同 profile 不清
    assert store.signature_cache_count() == 1
    store.close()


def test_signature_profile_change_clears_cache(tmp_path):
    store = open_store(str(tmp_path))
    try:
        assert store.put_signature(_digest(1), "旧缓存", None, None, None) is True
        assert store.ensure_signature_profile("") == 0
        assert store.ensure_signature_profile("abc12345") == 1  # 变更 → 清空
        assert store.signature_cache_count() == 0
        assert store.meta_get("screenshot_profile") == "abc12345"
    finally:
        store.close()


def _digest(seed: int) -> bytes:
    """确定性测试 digest：任意互不相同的 32 字节（模拟 SHA-256 摘要）。"""
    return bytes(((seed * 37 + i * 11) % 256) for i in range(32))


def _set_updated_ts(store, sig: bytes, ts: int) -> None:
    """白盒：直接改写指定签名的 updated_ts（控制淘汰顺序用）。"""
    store._conn.execute(
        "UPDATE screenshot_signature_cache SET updated_ts = ? WHERE signature = ?",
        (int(ts), sig),
    )
    store._conn.commit()


def test_insert_and_query_roundtrip(tmp_path):
    store = open_store(str(tmp_path))
    first = _insert(store, 1000, "第一条")
    second = _insert(store, 2000, "第二条")
    assert first == 1 and second == 2  # 自增 id
    assert store.count() == 2
    assert store.first_last_ts() == (1000, 2000)
    assert [ts for _id, ts in store.entries()] == [1000, 2000]  # 按 ts 升序
    text, original = store.record(first)
    assert text == "第一条"
    assert original == b"original-1000"
    assert store.thumbnail(first) == b"thumb-1000"
    store.close()


def test_missing_record_returns_none(tmp_path):
    store = open_store(str(tmp_path))
    assert store.record(999) is None
    assert store.thumbnail(999) is None
    store.close()


def test_empty_database_returns_none_and_empty(tmp_path):
    store = open_store(str(tmp_path))
    assert store.first_last_ts() is None
    assert store.entries() == []
    assert store.count() == 0
    store.close()


def test_empty_game_dir_degrades_to_none():
    assert open_store("") is None  # 未提供游戏目录：不入库（与 translation_store 一致）


def test_database_persists_across_connections(tmp_path):
    store = open_store(str(tmp_path))
    _insert(store, 1234567890123, "持久化")
    store.close()
    reopened = open_store(str(tmp_path))
    assert reopened.count() == 1
    text, _original = reopened.record(1)
    assert text == "持久化"
    reopened.close()


def test_delete_removes_only_target_record(tmp_path):
    store = open_store(str(tmp_path))
    _insert(store, 1000, "第一条")
    second = _insert(store, 2000, "第二条")
    third = _insert(store, 3000, "第三条")
    assert store.delete(second) is True
    assert store.count() == 2
    assert store.record(second) is None  # 被删记录不可再读
    assert [ts for _id, ts in store.entries()] == [1000, 3000]  # 其余记录保留
    assert store.record(third)[0] == "第三条"
    store.close()


def test_delete_missing_id_returns_false(tmp_path):
    store = open_store(str(tmp_path))
    _insert(store, 1000, "唯一一条")
    assert store.delete(999) is False  # id 不存在：未命中
    assert store.count() == 1
    store.close()


def test_delete_persists_after_reopen(tmp_path):
    store = open_store(str(tmp_path))
    _insert(store, 1000, "保留")
    victim = _insert(store, 2000, "将被删除")
    store.close()
    reopened = open_store(str(tmp_path))
    assert reopened.delete(victim) is True
    reopened.close()
    final = open_store(str(tmp_path))
    assert final.count() == 1
    assert final.record(victim) is None
    final.close()


def test_schema_matches_specification(tmp_path):
    import sqlite3

    store = open_store(str(tmp_path))
    store.close()
    connection = sqlite3.connect(tmp_path / "renpy_overlay_cache" / "screenshot.db")
    columns = {row[1]: row[2] for row in connection.execute("PRAGMA table_info(game_screenshot)")}
    connection.close()
    assert columns == {
        "id": "INTEGER",
        "ts": "BIGINT",
        "ocr_text": "TEXT",
        "img_original": "BLOB",
        "img_thumbnail": "BLOB",
    }


# ---- 签名缓存（遥控器自动化持久化两级命中；experiment 精确哈希） ---------------------


def test_signature_cache_schema_and_autoincrement(tmp_path):
    """表列集合固定（含感知签名时代的遗留预筛列）；AUTOINCREMENT 不复用 rowid。"""
    import sqlite3

    store = open_store(str(tmp_path))
    assert store.put_signature(_digest(1), "甲", 100, 50, None) is True
    assert store.put_signature(_digest(2), "乙", None, None, None) is True
    assert store.signature_cache_count() == 2
    connection = sqlite3.connect(tmp_path / "renpy_overlay_cache" / "screenshot.db")
    columns = {
        row[1]: row[2]
        for row in connection.execute("PRAGMA table_info(screenshot_signature_cache)")
    }
    sequence = connection.execute(
        "SELECT seq FROM sqlite_sequence WHERE name = 'screenshot_signature_cache'"
    ).fetchone()
    means = connection.execute("SELECT region_mean_0 FROM screenshot_signature_cache").fetchall()
    connection.close()
    assert columns == {
        "id": "INTEGER",
        "signature": "BLOB",
        "translated": "TEXT",
        "region_width": "INTEGER",
        "region_height": "INTEGER",
        **{f"region_mean_{i}": "INTEGER" for i in range(8)},
        "screenshot_id": "INTEGER",
        "created_ts": "BIGINT",
        "updated_ts": "BIGINT",
    }
    assert sequence is not None  # AUTOINCREMENT 已登记（rowid 不复用）
    assert all(row[0] == 0 for row in means)  # 遗留预筛列新行统一填 0
    store.close()


def test_signature_put_and_lookup_roundtrip(tmp_path):
    store = open_store(str(tmp_path))
    sig = _digest(100)
    assert store.put_signature(sig, "缓存译文", 300, 200, 7) is True
    assert store.lookup_signature(sig) == "缓存译文"
    assert store.lookup_signature(_digest(101)) is None  # 不同 digest 不命中
    store.close()


def test_signature_put_dedup_overwrites_instead_of_insert(tmp_path):
    store = open_store(str(tmp_path))
    sig = _digest(100)
    assert store.put_signature(sig, "旧译文", None, None, None) is True
    assert store.put_signature(sig, "新译文", None, None, None) is True
    assert store.signature_cache_count() == 1  # 同哈希条目覆盖不新增
    assert store.lookup_signature(sig) == "新译文"
    store.close()


def test_legacy_signature_rows_never_match_digest_queries(tmp_path):
    """旧感知签名行（512 字节）与 digest（32 字节）长度天然不同、永不互命中。

    兼容策略：旧数据无需迁移——新链路（精确哈希）只发 32 字节 digest，与旧行
    字节长度不同恒未命中（无害残留），随冷端随机水位淘汰自然清出；双算法
    并存后 512B 查询一律按感知路径处理（需区均值），旧感知行由感知方案
    （algo=2）原生复用，精确方案永不触碰。
    """
    store = open_store(str(tmp_path))
    legacy = bytes((i * 7) % 256 for i in range(512))  # 512B 感知签名形态
    store._conn.execute(
        "INSERT INTO screenshot_signature_cache ("
        "signature, translated, region_width, region_height, "
        "region_mean_0, region_mean_1, region_mean_2, region_mean_3, "
        "region_mean_4, region_mean_5, region_mean_6, region_mean_7, "
        "screenshot_id, created_ts, updated_ts) "
        "VALUES (?, ?, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, NULL, 1, 1)",
        (legacy, "旧时代译文"),
    )
    store._conn.commit()
    assert store.signature_cache_count() == 1
    assert store.lookup_signature(legacy[:32]) is None  # 32B digest 与旧行长度不同恒未命中
    digest = _digest(100)
    assert store.put_signature(digest, "新译文", None, None, None) is True
    assert store.lookup_signature(digest) == "新译文"  # 新旧互不干扰
    # 512B 查询（缺区均值）按感知路径防御性未命中，同样不会误复用精确行
    assert store.lookup_signature(legacy) is None
    store.close()


def test_signature_empty_translated_rejected(tmp_path):
    """空白译文拒写（精确哈希无量化碰撞，空白画面准入护栏已随实验移除）。"""
    store = open_store(str(tmp_path))
    assert store.put_signature(_digest(100), "   ", None, None, None) is False
    assert store.signature_cache_count() == 0
    store.close()


def test_signature_lookup_refreshes_updated_ts(tmp_path):
    store = open_store(str(tmp_path))
    sig = _digest(100)
    assert store.put_signature(sig, "译文", None, None, None) is True
    _set_updated_ts(store, sig, 1000)
    assert store.lookup_signature(sig) == "译文"
    row = store._conn.execute(
        "SELECT updated_ts FROM screenshot_signature_cache WHERE signature = ?",
        (sig,),
    ).fetchone()
    assert row is not None and int(row[0]) > 1000  # LRU 活性已刷新
    store.close()


def test_signature_lookup_persists_after_reopen(tmp_path):
    store = open_store(str(tmp_path))
    sig = _digest(102)
    assert store.put_signature(sig, "跨会话", None, None, None) is True
    store.close()
    reopened = open_store(str(tmp_path))
    assert reopened.lookup_signature(sig) == "跨会话"
    reopened.close()


def test_signature_prune_cold_random_watermark(tmp_path):
    """水位淘汰：超上限后仅冷端（最旧一半）采样删除，热端条目全部存活。"""
    store = open_store(str(tmp_path))
    store._rng = random.Random(42)  # 固定随机源保证确定性
    sigs = {k: _digest(k) for k in range(105)}
    for k in range(105):
        assert store.put_signature(sigs[k], f"v{k}", None, None, None, capacity=100) is True
        _set_updated_ts(store, sigs[k], 1000 + k)  # 递增：淘汰顺序稳定可控
    # k=100 写入后 count=101 触发淘汰：删 6 条至水位 95；采样仅在
    # updated_ts 最旧一半（rn≤50 ⇔ ts 1000..1049 ⇔ k0..k49）内进行
    assert store.signature_cache_count() == 99  # 95 + k101..k104 四条
    survived_cold = store._conn.execute(
        "SELECT COUNT(*) FROM screenshot_signature_cache WHERE updated_ts <= 1049"
    ).fetchone()[0]
    survived_hot = store._conn.execute(
        "SELECT COUNT(*) FROM screenshot_signature_cache WHERE updated_ts >= 1050"
    ).fetchone()[0]
    assert int(survived_cold) == 44  # 冷端 50 条被采样删除 6 条
    assert int(survived_hot) == 55  # 热端（k50..k104）结构性零淘汰
    assert store.lookup_signature(sigs[104]) == "v104"  # 最新条目免疫淘汰且可命中
    store.close()


def test_signature_store_degraded_short_circuits(tmp_path):
    """降级短路:_broken 后 lookup/put/prune/count 全部安全返回空值。"""
    store = open_store(str(tmp_path))
    store._broken = True  # 白盒置位(真实路径由 sqlite 错误触发)
    sig = _digest(100)
    assert store.lookup_signature(sig) is None
    assert store.put_signature(sig, "译文", None, None, None) is False
    assert store.prune_cold_random(100) == 0
    assert store.signature_cache_count() == -1
    store.close()


# ---- 感知签名路径(算法 2;512B 网格 + 区均值预筛) ----------------------------------


def _sig_phase(base: int, k: int) -> tuple[int, ...]:
    """互不命中的 512 格网格签名族:6 格周期三正三负相位(区均值 = base±1.25)。"""
    return tuple(base + (20 if (i + k) % 6 < 3 else -20) for i in range(512))


def test_perceptual_put_and_lookup_roundtrip(tmp_path):
    """感知路径:同网格命中、不同相位网格不命中(零超阈判据,与精确版互斥)。"""
    store = open_store(str(tmp_path))
    sig = _sig_phase(100, 0)
    means = region_means(sig)
    assert store.put_signature(bytes(sig), "缓存译文", 300, 200, 7, means=means) is True
    assert store.lookup_signature(bytes(sig), means) == "缓存译文"
    other = _sig_phase(100, 1)  # 同粗筛但零超阈判据下互不命中
    assert store.lookup_signature(bytes(other), region_means(other)) is None
    store.close()


def test_perceptual_zero_tolerance_variant_hits(tmp_path):
    """零超阈变体(全格差恰 8)与原签名互为命中(预筛阈值 9 内不误排斥)。"""
    store = open_store(str(tmp_path))
    sig = _sig_phase(100, 0)
    variant = tuple(v + 8 for v in sig)
    assert (
        store.put_signature(
            bytes(variant), "变体译文", None, None, None, means=region_means(variant)
        )
        is True
    )
    assert store.lookup_signature(bytes(sig), region_means(sig)) == "变体译文"
    store.close()


def test_perceptual_dedup_overwrites_instead_of_insert(tmp_path):
    """感知路径去重:相似条目(预筛+零超阈)覆盖译文,不新增行。"""
    store = open_store(str(tmp_path))
    sig = _sig_phase(100, 0)
    means = region_means(sig)
    assert store.put_signature(bytes(sig), "旧译文", None, None, None, means=means) is True
    assert store.put_signature(bytes(sig), "新译文", None, None, None, means=means) is True
    assert store.signature_cache_count() == 1
    assert store.lookup_signature(bytes(sig), means) == "新译文"
    store.close()


def test_perceptual_blank_signature_rejected(tmp_path):
    """空白/纯色画面(网格极差 < 16)拒写:感知方案专属护栏(精确方案无护栏)。"""
    store = open_store(str(tmp_path))
    blank = tuple([128] * 512)
    assert (
        store.put_signature(bytes(blank), "黑场", None, None, None, means=region_means(blank))
        is False
    )
    assert store.signature_cache_count() == 0
    store.close()


def test_perceptual_missing_means_defensive(tmp_path):
    """感知路径缺 means 防御:写入拒绝、查询未命中(调用方 signature_means 分派兜底)。"""
    store = open_store(str(tmp_path))
    sig = bytes(_sig_phase(100, 0))
    assert store.put_signature(sig, "译文", None, None, None) is False
    assert store.lookup_signature(sig) is None
    assert store.signature_cache_count() == 0
    store.close()


def test_mixed_algo_rows_never_cross_hit(tmp_path):
    """混存互不误命中:digest 行与网格行共存,两算法查询互不命中对方。

    场景:同一画面在两算法下各写一行(切换算法后重复翻译的结果)。
    精确查询(32B digest)永不匹配 512B 网格行;感知查询经 length=512
    预筛永不触碰 digest 行;长度细比较(bytes_to_signature 后 32≠512)
    作为第二重保险。
    """
    store = open_store(str(tmp_path))
    grid = _sig_phase(100, 0)
    digest = bytes(range(32))  # 任意 32B digest 形态
    assert store.put_signature(digest, "精确", None, None, None) is True
    assert (
        store.put_signature(bytes(grid), "感知", None, None, None, means=region_means(grid)) is True
    )
    assert store.signature_cache_count() == 2
    assert store.lookup_signature(digest) == "精确"
    assert store.lookup_signature(digest, region_means(grid)) == "精确"  # means 多余不影响精确路径
    assert store.lookup_signature(bytes(grid), region_means(grid)) == "感知"
    assert store.lookup_signature(bytes(grid), region_means(grid)) != "精确"
    # 网格行 digest 查询:32B 参数 ≠ 512B 行,永不命中
    assert store.lookup_signature(bytes(grid)[:32]) is None
    store.close()


def test_mixed_algo_dark_boundary_never_cross_hits(tmp_path):
    """近黑边界:感知查询区均值趋 0(digest 行 region_mean=0 恰在预筛容差内),
    仍不得命中 digest 行(length=512 预筛 + 长度细比较双保险)。"""
    store = open_store(str(tmp_path))
    digest = bytes(range(32))
    assert store.put_signature(digest, "精确", None, None, None) is True
    dark = tuple(30 if i % 10 == 0 else 2 for i in range(512))  # 极差 28 可写入;区均值 ≈5
    assert (
        store.put_signature(bytes(dark), "暗场感知", None, None, None, means=region_means(dark))
        is True
    )
    means = region_means(dark)
    assert all(abs(m) <= 9 for m in means)  # 区均值确实落在 digest 行 0 的预筛容差内
    assert store.lookup_signature(bytes(dark), means) == "暗场感知"
    other_dark = _sig_phase(100, 0)  # 区均值 ≈100:与暗场行/digest 行预筛均互斥
    assert store.lookup_signature(bytes(other_dark), region_means(other_dark)) is None
    assert store.lookup_signature(digest) == "精确"  # digest 行未被感知查询污染
    store.close()
