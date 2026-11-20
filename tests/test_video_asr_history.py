"""语音识别历史窗口的离线验证：显示纯函数、表格模型、播放互斥与音频导出。

遵循项目离线测试约定：不实例化 QWidget（窗口几何与交互不测），显示/删除
回位/导出抽成模块级纯函数直接验证；模型仅依赖 QCoreApplication（无显示
环境），配合 stub store / stub 播放器验证列表加载、播放互斥与刷新；窗口层
导出用 ``__new__`` 跳过 QWidget 初始化 + 鸭子 stub 验证。
"""

from __future__ import annotations

import types

import pytest
from PyQt6.QtCore import QCoreApplication, Qt

from renpy_overlay.video.asr_history_window import (
    COPY_SEPARATOR,
    EXPORT_DIR_NAME,
    EXPORT_EXPORTED,
    EXPORT_FAILED,
    EXPORT_SKIPPED,
    HEADERS,
    MATCH_COLOR,
    TEXT_COLUMN,
    TRANSLATION_COLUMN,
    VOLUME_WHEEL_STEP,
    AsrHistoryWindow,
    _AsrTableModel,
    _index_after_delete,
    blob_extension,
    clamp_volume,
    copy_line,
    duration_cell_text,
    export_audio_bytes,
    export_target_dir,
    format_duration,
    next_match,
    normalize,
    volume_from_wheel,
)
from renpy_overlay.video.asr_store import open_store


@pytest.fixture(scope="module", autouse=True)
def _qt_core_app():
    """QAbstractTableModel 是 QObject：无显示环境下用 QCoreApplication 兜底。"""
    app = QCoreApplication.instance()
    if app is None:
        app = QCoreApplication([])
    yield app


# ---------------------------------------------------------------- 显示纯函数


def test_format_duration_mmss():
    assert format_duration(0) == "00:00"
    assert format_duration(65) == "01:05"
    assert format_duration(600) == "10:00"
    assert format_duration(-3) == "00:00"  # 负值钳零


def test_duration_cell_text_playing_shows_countdown():
    assert duration_cell_text(90, playing_row=1, row=1, remaining=42) == "00:42"
    assert duration_cell_text(90, playing_row=1, row=0, remaining=42) == "01:30"
    assert duration_cell_text(90, playing_row=None, row=1, remaining=0) == "01:30"
    # 倒计时到 0（结束瞬间）也以剩余值为准
    assert duration_cell_text(90, playing_row=2, row=2, remaining=0) == "00:00"


def test_index_after_delete_reposition():
    assert _index_after_delete(2, 5) == 2  # 原位保持（下一行顺位前移）
    assert _index_after_delete(4, 4) == 3  # 删末尾行回退到前一行
    assert _index_after_delete(0, 0) == -1  # 删光


def test_copy_line_includes_text_and_translation():
    """Ctrl+C 复制格式：原文与译文以制表符分隔；空侧省略。"""
    assert copy_line("你好世界", "Hello world") == f"你好世界{COPY_SEPARATOR}Hello world"
    assert copy_line("你好世界", "") == "你好世界"  # 旧记录译文为空
    assert copy_line("", "Hello world") == "Hello world"
    assert copy_line("  ", "  ") == ""  # 两侧均空白：调用方跳过
    assert copy_line(None, None) == ""


# ---------------------------------------------------------------- 表格模型


class _StubStore:
    """AsrStore 鸭子接口 stub：entries/audio 由测试注入。"""

    def __init__(self, records=None, audio_bytes=b""):
        self.records = records or []
        self.audio_bytes = audio_bytes
        self.deleted: list[int] = []

    def entries(self):
        return list(self.records)

    def audio(self, asr_id):
        return self.audio_bytes

    def delete(self, asr_id):
        self.deleted.append(asr_id)
        self.records = [r for r in self.records if r[0] != asr_id]
        return True


def test_headers_and_columns():
    assert HEADERS == ("播放", "时长", "语音文本", "译文")
    assert TEXT_COLUMN == 2
    assert TRANSLATION_COLUMN == 3


def test_model_data_four_columns():
    model = _AsrTableModel(None)
    model.set_records([(1, 65, "你好世界", "Hello world"), (2, 30, "再会", "Goodbye")])
    assert model.rowCount() == 2
    # 第一列不放数据（按钮由 setIndexWidget 呈现）
    assert model.data(model.index(0, 0)) is None
    assert model.data(model.index(0, 1)) == "01:05"
    assert model.data(model.index(0, TEXT_COLUMN)) == "你好世界"
    assert model.data(model.index(0, TRANSLATION_COLUMN)) == "Hello world"
    assert model.data(model.index(1, 1)) == "00:30"
    assert model.data(model.index(1, TRANSLATION_COLUMN)) == "Goodbye"


def test_model_playing_row_shows_countdown():
    model = _AsrTableModel(None)
    model.set_records([(1, 90, "文本", "译文")])
    model.set_playing_row(0)
    model.set_remaining(42)
    assert model.playing_row == 0
    assert model.data(model.index(0, 1)) == "00:42"
    model.set_playing_row(None)  # 全部停止：恢复时长
    assert model.data(model.index(0, 1)) == "01:30"


def test_model_row_id_and_text_helpers():
    model = _AsrTableModel(None)
    model.set_records([(7, 10, "文本A", "译文A")])
    assert model.row_id_at(0) == 7
    assert model.row_id_at(9) is None
    assert model.duration_at(0) == 10
    assert model.text_at(0) == "文本A"
    assert model.text_at(9) == ""
    assert model.translation_at(0) == "译文A"
    assert model.translation_at(9) == ""


def test_model_readonly_flags():
    model = _AsrTableModel(None)
    model.set_records([(1, 10, "文本", "译文")])
    for column in range(len(HEADERS)):
        flags = model.flags(model.index(0, column))
        assert flags & Qt.ItemFlag.ItemIsEnabled
        assert not (flags & Qt.ItemFlag.ItemIsEditable), "历史窗口为只读浏览"


# ---------------------------------------------------------------- 播放互斥（状态机）

# 窗口类的播放状态机逻辑以模型 + stub 播放器等价驱动：
# set_playing_row 的互斥语义（切播放先清旧行）在模型层验证。


def test_playing_row_switch_clears_previous():
    model = _AsrTableModel(None)
    model.set_records([(1, 10, "A", "甲"), (2, 20, "B", "乙")])
    model.set_playing_row(0)
    model.set_remaining(5)
    assert model.data(model.index(0, 1)) == "00:05"
    model.set_playing_row(1)  # 切换：旧行恢复时长、新行进入倒计时
    assert model.data(model.index(0, 1)) == "00:10"
    model.set_remaining(18)
    assert model.data(model.index(1, 1)) == "00:18"
    assert model.playing_row == 1


# ---------------------------------------------------------------- 查找（参考翻译历史）


def test_normalize_strips_and_casefolds():
    assert normalize(None) == ""
    assert normalize("  Hello World ") == "hello world"


def test_next_match_partial_text_match_any_column():
    """部分文字匹配：任一数据列包含查询词即命中（时长/文本/译文三列参与）。"""
    rows = [("01:30", "你好世界", "Hello"), ("02:00", "Goodbye", "再见"), ("00:45", "再会", "")]
    assert next_match(rows, "世界", -1, True) == 0  # 文本列子串
    assert next_match(rows, "01:3", -1, True) == 0  # 时长列子串
    assert next_match(rows, "goodbye", -1, True) == 1  # 不区分大小写
    assert next_match(rows, "再见", -1, True) == 1  # 译文列子串
    assert next_match(rows, "不存在的词", -1, True) == -1


def test_next_match_cycle_and_direction():
    rows = [("01:00", "A", ""), ("02:00", "B", ""), ("03:00", "AB", "")]
    # forward：从当前行下一行开始循环
    assert next_match(rows, "a", 0, True) == 2
    assert next_match(rows, "a", 2, True) == 0  # 循环回绕
    # backward：从当前行上一行开始循环
    assert next_match(rows, "a", 2, False) == 0
    assert next_match(rows, "a", 0, False) == 2  # 循环回绕
    # start=-1：next 从第 0 行、prev 从最后一行开始
    assert next_match(rows, "a", -1, True) == 0
    assert next_match(rows, "a", -1, False) == 2


def test_next_match_empty_query_or_rows():
    assert next_match([], "a", -1, True) == -1  # 空表
    assert next_match([("01:00", "A", "")], "", -1, True) == -1  # 空查询
    assert next_match([("01:00", "A", "")], "  ", -1, True) == -1  # 空白查询


def test_model_query_highlights_matching_rows():
    model = _AsrTableModel(None)
    model.set_records([(1, 65, "你好世界", "Hello world"), (2, 30, "Goodbye", "再见")])
    model.set_query("世界")
    assert model.data(model.index(0, TEXT_COLUMN), Qt.ItemDataRole.BackgroundRole) == MATCH_COLOR
    assert model.data(model.index(1, TEXT_COLUMN), Qt.ItemDataRole.BackgroundRole) is None
    # 时长列也参与匹配：查询子串命中时长文本
    model.set_query("00:3")
    assert model.data(model.index(1, 1), Qt.ItemDataRole.BackgroundRole) == MATCH_COLOR
    assert model.data(model.index(0, 1), Qt.ItemDataRole.BackgroundRole) is None
    # 译文列参与匹配
    model.set_query("再见")
    assert (
        model.data(model.index(1, TRANSLATION_COLUMN), Qt.ItemDataRole.BackgroundRole)
        == MATCH_COLOR
    )
    assert model.data(model.index(0, TRANSLATION_COLUMN), Qt.ItemDataRole.BackgroundRole) is None
    # 清空查询：高亮消失
    model.set_query("")
    assert model.data(model.index(1, 1), Qt.ItemDataRole.BackgroundRole) is None


# ---------------------------------------------------------------- 音量控制条


def test_volume_from_wheel_step_and_clamp():
    """音量条滚轮步进：上滚增、下滚减、钳制 0..100。"""
    assert volume_from_wheel(120, 50) == 50 + VOLUME_WHEEL_STEP
    assert volume_from_wheel(-120, 50) == 50 - VOLUME_WHEEL_STEP
    assert volume_from_wheel(120, 98) == 100  # 上限钳制
    assert volume_from_wheel(-120, 2) == 0  # 下限钳制


def test_clamp_volume():
    assert clamp_volume(0) == 0
    assert clamp_volume(100) == 100
    assert clamp_volume(-5) == 0  # 负值钳零
    assert clamp_volume(150) == 100  # 超界钳满


def test_on_volume_changed_forwards_to_player():
    """音量滑块 → 播放适配器：所有条目共用同一音量（切换条目不重置）。"""
    calls: list[int] = []
    fake = types.SimpleNamespace(
        _player=types.SimpleNamespace(set_volume=lambda v: calls.append(v))
    )
    AsrHistoryWindow._on_volume_changed(fake, 40)
    AsrHistoryWindow._on_volume_changed(fake, 80)
    assert calls == [40, 80]


def test_reset_volume_sets_slider_to_mute():
    """每次打开（含隐藏后再显示）音量重置为静音 0。

    须显式同步适配器：Qt 的 valueChanged 信号仅在数值变化时发出，滑块
    已为 0 时重复 setValue(0) 不触发——若依赖信号，初始/重复重置场景下
    适配器保持 QAudioOutput 默认最大音量，滑块显示与实际播放脱节
    （实测 logs/renpy_overlay_20261011_211608.log）。"""
    slider_sets: list[int] = []
    player_calls: list[int] = []
    blocks: list[bool] = []
    fake = types.SimpleNamespace(
        _volume_slider=types.SimpleNamespace(
            setValue=lambda v: slider_sets.append(v),
            blockSignals=lambda flag: blocks.append(flag),
        ),
        _player=types.SimpleNamespace(set_volume=lambda v: player_calls.append(v)),
    )
    AsrHistoryWindow._reset_volume(fake)
    assert slider_sets == [0], "滑块应重置为静音显示"
    assert player_calls == [0], "重置必须显式应用静音到适配器（不依赖信号）"
    assert blocks == [True, False], "setValue 期间应屏蔽信号（避免重复同步）"


# ---------------------------------------------------------------- 音频导出纯函数


def _wav_blob(payload: bytes = b"data") -> bytes:
    """构造带 RIFF/WAVE 魔数的伪 wav 字节（导出只认魔数，不解析内容）。"""
    return b"RIFF" + (36 + len(payload)).to_bytes(4, "little") + b"WAVE" + payload


def test_export_target_dir_is_sibling_of_db(tmp_path):
    """导出目录与 asr.db 同级（renpy_overlay_cache\\asr），非其子目录。"""
    db_path = tmp_path / "renpy_overlay_cache" / "asr.db"
    target = export_target_dir(db_path)
    assert target == db_path.parent / EXPORT_DIR_NAME
    assert target.parent == db_path.parent
    assert target.name == "asr"


def test_blob_extension_by_magic():
    """扩展名按 BLOB 魔数推断：wav/ogg/mp3，未知兜底 .wav。"""
    assert blob_extension(_wav_blob()) == ".wav"
    assert blob_extension(b"OggS\x00\x02") == ".ogg"
    assert blob_extension(b"ID3\x04\x00") == ".mp3"
    assert blob_extension(b"\xff\xfb\x90\x00") == ".mp3"
    assert blob_extension(b"") == ".wav"  # 空由调用方先拦截，此处仅兜底


def test_export_creates_dir_and_writes_original_bytes(tmp_path):
    """目录不存在自动创建；写入字节与 BLOB 逐位一致，不转码。"""
    store = open_store(tmp_path)
    blob = _wav_blob("原始字节".encode())
    store.insert(blob, "你好", 2, "Hello")
    target_dir = export_target_dir(store.path)
    assert not target_dir.exists()
    assert export_audio_bytes(blob, target_dir, 1) == EXPORT_EXPORTED
    out = target_dir / "1.wav"
    assert out.read_bytes() == blob  # 数据库原始字节，逐位一致
    store.close()


def test_export_filename_uses_decimal_primary_key(tmp_path):
    """文件名 = 主键十进制字符串（无前导零）+ 魔数扩展名。"""
    blob = b"OggSpayload"
    assert export_audio_bytes(blob, tmp_path, 123) == EXPORT_EXPORTED
    assert (tmp_path / "123.ogg").read_bytes() == blob


def test_export_skips_existing_file_and_directory_never_overwrites(tmp_path):
    """重名（文件或目录同名）一律跳过，绝不覆盖/截断。"""
    blob = _wav_blob(b"new")
    target_dir = tmp_path / "out"
    target_dir.mkdir()
    (target_dir / "7.wav").write_bytes(b"stale")
    assert export_audio_bytes(blob, target_dir, 7) == EXPORT_SKIPPED
    assert (target_dir / "7.wav").read_bytes() == b"stale"  # 原内容未被覆盖
    (target_dir / "8.wav").mkdir()  # 同名目录同样跳过
    assert export_audio_bytes(blob, target_dir, 8) == EXPORT_SKIPPED
    assert (target_dir / "8.wav").is_dir()


def test_export_empty_blob_skipped_without_file(tmp_path):
    assert export_audio_bytes(b"", tmp_path, 3) == EXPORT_SKIPPED
    assert not (tmp_path / "3.wav").exists()


def test_export_failed_when_dir_creation_fails(tmp_path):
    """目录创建失败（父路径被文件占位）→ failed；不抛出。"""
    blocker = tmp_path / "blocked"
    blocker.write_text("file", encoding="ascii")
    assert export_audio_bytes(_wav_blob(), blocker / "sub", 3) == EXPORT_FAILED
    assert not (blocker / "sub").exists()


# ---------------------------------------------------------------- 窗口层导出


class _StubButton:
    """QPushButton 替身：记录启用状态变化。"""

    def __init__(self) -> None:
        self.enabled = False
        self.enabled_history: list[bool] = []

    def setEnabled(self, value: bool) -> None:  # noqa: N802 - Qt 约定
        self.enabled = value
        self.enabled_history.append(value)


class _StubTimer:
    """QTimer 替身：记录启动次数，分片由测试手动步进。"""

    def __init__(self) -> None:
        self.started = 0

    def start(self) -> None:
        self.started += 1


class _StubIndex:
    def __init__(self, row: int) -> None:
        self._row = row

    def row(self) -> int:
        return self._row


class _StubTable:
    def __init__(self, row: int) -> None:
        self._row = row

    def currentIndex(self):  # noqa: N802 - Qt 约定
        return _StubIndex(self._row)


class _StubModel:
    """表格模型替身：rowCount / row_id_at 由 id 列表驱动。"""

    def __init__(self, ids: list[int]) -> None:
        self._ids = list(ids)

    def rowCount(self) -> int:  # noqa: N802 - Qt 约定
        return len(self._ids)

    def row_id_at(self, row: int) -> int | None:
        return self._ids[row] if 0 <= row < len(self._ids) else None


def _make_host(store, ids: list[int], selected_row: int = -1) -> AsrHistoryWindow:
    """构造窗口层测试替身：跳过 QWidget 初始化，鸭子注入导出方法触碰的成员。"""
    host = AsrHistoryWindow.__new__(AsrHistoryWindow)
    host._store = store
    host._model = _StubModel(ids)
    host._table = _StubTable(selected_row)
    host._export_btn = _StubButton()
    host._export_all_btn = _StubButton()
    host._export_timer = _StubTimer()
    host._export_ids = []
    host._export_stats = [0, 0, 0]
    return host


def test_window_export_selected_writes_selected_record(tmp_path):
    """单条导出：按选中记录主键写 <asr_id>.wav；不走分片。"""
    store = open_store(tmp_path)
    blob = _wav_blob(b"selected")
    store.insert(blob, "你好", 2, "Hello")
    host = _make_host(store, [1], selected_row=0)
    host._export_selected()
    assert (export_target_dir(store.path) / "1.wav").read_bytes() == blob
    assert host._export_timer.started == 0
    store.close()


def test_window_export_selected_without_selection_or_store_is_safe(tmp_path):
    """无选中 / store 不可用：只记日志安全返回，不建目录、不抛出。"""
    store = open_store(tmp_path)
    host = _make_host(store, [1], selected_row=-1)
    host._export_selected()
    assert not export_target_dir(store.path).exists()
    host_no_store = _make_host(None, [1], selected_row=0)
    host_no_store._export_selected()
    assert host_no_store._export_timer.started == 0
    store.close()


def test_window_export_all_guards_empty_db_reentry_and_missing_store(tmp_path):
    """空库 / store 不可用不启动；进行中重复点击被忽略（防重入）。"""
    _make_host(None, [])._export_all()  # store None：安全返回
    store = open_store(tmp_path)
    empty = _make_host(store, [])
    empty._export_all()  # 空库
    assert empty._export_timer.started == 0

    store.insert(_wav_blob(b"a"), "a", 1, "甲")
    store.insert(_wav_blob(b"b"), "b", 1, "乙")
    host = _make_host(store, [1, 2])
    host._export_all()
    assert host._export_timer.started == 1
    assert host._export_all_btn.enabled is False  # 进行中禁用防重入
    assert host._export_btn.enabled is False
    assert host._export_ids == [1, 2]
    host._export_all()  # 重复点击：忽略
    assert host._export_timer.started == 1
    assert host._export_ids == [1, 2]
    store.close()


def test_window_export_all_step_exports_all_and_skips_existing(tmp_path):
    """全部导出不受选中影响，逐条写库中原始字节；已存在跳过且不覆盖。"""
    store = open_store(tmp_path)
    blob_a, blob_b = _wav_blob(b"A"), _wav_blob(b"B")
    store.insert(blob_a, "a", 1, "甲")
    store.insert(blob_b, "b", 1, "乙")
    host = _make_host(store, [1, 2], selected_row=0)
    target_dir = export_target_dir(store.path)
    target_dir.mkdir(parents=True)
    (target_dir / "1.wav").write_bytes(b"existing")  # 预置重名文件
    host._export_all()
    host._export_all_step()  # 手动泵分片（两条在同一批内完成）
    assert host._export_ids == []
    assert (target_dir / "1.wav").read_bytes() == b"existing"  # 未覆盖
    assert (target_dir / "2.wav").read_bytes() == blob_b
    assert host._export_stats == [1, 1, 0]  # 成功 1 / 跳过 1 / 失败 0
    assert host._export_all_btn.enabled is True  # 完成后恢复
    assert host._export_btn.enabled is True  # 有选中行：恢复可用
    store.close()


def test_window_export_all_step_tolerates_deleted_record(tmp_path):
    """导出进行中条目被删除（audio 返回 None）：计入失败，不中断其余记录。"""
    store = open_store(tmp_path)
    store.insert(_wav_blob(b"A"), "a", 1, "甲")
    host = _make_host(store, [1, 99])  # id=99 已不在库中
    host._export_all()
    host._export_all_step()
    assert host._export_stats == [1, 0, 1]
    assert host._export_all_btn.enabled is True
    store.close()


def test_window_export_all_abort_when_dir_creation_fails(tmp_path):
    """导出目录创建失败（路径被同名文件占位）：立即中止，不启动分片。"""
    store = open_store(tmp_path)
    store.insert(_wav_blob(b"A"), "a", 1, "甲")
    occupied = export_target_dir(store.path)
    occupied.write_text("occupied", encoding="ascii")  # 导出目录路径被同名文件占用
    host = _make_host(store, [1])
    host._export_all()
    assert host._export_timer.started == 0
    assert host._export_ids == []  # 未进入在途
    assert host._export_all_btn.enabled_history == []  # 中止前未触碰按钮状态
    store.close()
