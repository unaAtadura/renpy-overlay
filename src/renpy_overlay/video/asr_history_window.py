"""语音识别历史窗口：四列浏览 ``asr.db``（播放/时长倒计时/语音文本/译文）。

布局与交互（需求给定 future_视频录制.txt，参考翻译/识曲历史窗口）：自上而下
三段式 —— 「查找」行（标签 + 输入框 + 上一个/下一个/删除/导出/全部导出按钮）、
音量控制条（拖拽/滚轮调节，所有播放条目共用同一音量，每次打开重置为静音 0）、
下部 QTableView 四列表格 —— 第一列为播放/停止按钮（逐行 setIndexWidget），第二列
显示音频时长（播放中每秒倒计时剩余时长，停止或播放结束后恢复时长），第三列
为语音文本，第四列为译文。

行为约定（需求 + 查找参考翻译历史窗口）：

- 查找：部分文字匹配（任一数据列归一化后**包含**查询词即命中）、不区分
  大小写，上一个/下一个循环跳转到匹配行并整行高亮（时长/语音文本/译文
  三列参与匹配，播放按钮列除外）；无匹配与空库只记日志，不做界面提示；
- 删除：删除当前选中行并同步删除数据库记录，随后重建表格并原位回选；
  删除正在播放的行先停止播放；
- 复制：选中条目 Ctrl+C **同时复制原文与译文**（制表符分隔，译文为空时只复制原文；不复制时长或音频本身）；
- 播放互斥：同时只播放一条音频，点击其他播放按钮先停止前一条再播放新的；
- 导出：把选中/全部记录的音频**原始字节**写入 ``asr.db`` 同级的
  ``renpy_overlay_cache/asr`` 目录（文件名 ``<asr_id>.wav``，按 BLOB 魔数
  定扩展名，不转码）；重名一律跳过绝不覆盖，前台静默仅记日志；全部导出
  分片执行（每轮让出事件循环）且进行中禁用按钮防重入；
- 本窗口只读浏览已入库记录；窗口关闭 = 隐藏（单例复用，由宿主持有）。

离线测试约定：不构造真实 QWidget —— 换算/显示/查找/导出纯函数与表格模型
直接单测（模型仅依赖 QCoreApplication），播放适配器经鸭子接口注入 stub。
"""

from __future__ import annotations

import logging
from pathlib import Path

from PyQt6.QtCore import (
    QAbstractTableModel,
    QBuffer,
    QByteArray,
    QModelIndex,
    Qt,
    QTimer,
)
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSlider,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from .asr_store import AsrStore

logger = logging.getLogger("renpy_overlay.video.asr_history_window")

#: 四列表头（需求：播放/停止、时长倒计时、语音文本、译文）
HEADERS = ("播放", "时长", "语音文本", "译文")
#: 语音文本列（0-based；与译文列一同参与 Ctrl+C 复制）
TEXT_COLUMN = 2
#: 译文列（0-based；查找与高亮参与）
TRANSLATION_COLUMN = 3
#: 播放按钮的两种文案（需求：第一列显示播放/停止按钮）
PLAY_TEXT = "播放"
STOP_TEXT = "停止"
#: 匹配行高亮色（暗色系配色参照识曲历史窗口：深底浅字 + 蓝色强调）
MATCH_COLOR = QColor(45, 70, 110)
#: 模型接口的空父索引默认值（invalid QModelIndex 无状态，可共享；规避 B008）
_NO_PARENT = QModelIndex()


def format_duration(seconds: int) -> str:
    """时长显示 ``mm:ss``（纯函数）：负值钳零。"""
    seconds = max(0, int(seconds))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def normalize(text) -> str:
    """查找与比较用的归一化：None → 空串，去除首尾空白并转小写。"""
    return str(text or "").strip().casefold()


#: Ctrl+C 复制时原文与译文的分隔符（制表符：便于粘贴到表格/笔记）
COPY_SEPARATOR = "\t"


def copy_line(text, translation) -> str:
    """单条记录的剪贴板文本（纯函数）：原文与译文以制表符分隔。

    两侧都有内容时输出 ``原文\\t译文``；某一侧为空时只输出另一侧；
    两侧都为空返回空串（调用方跳过该行）。
    """
    text = str(text or "").strip()
    translation = str(translation or "").strip()
    if text and translation:
        return f"{text}{COPY_SEPARATOR}{translation}"
    return text or translation


#: 音量滚轮的单次步进（0-100 刻度）
VOLUME_WHEEL_STEP = 5


def volume_from_wheel(delta_y: int, current: int, step: int = VOLUME_WHEEL_STEP) -> int:
    """音量条滚轮步进（纯函数）：上滚增、下滚减。

    结果钳制到 0..100；delta_y 为 0 时保持原值。
    """
    direction = 1 if delta_y > 0 else -1
    return max(0, min(100, current + direction * step))


def clamp_volume(value: int) -> int:
    """音量刻度钳制到 0..100（纯函数，适配器 set_volume 用）。"""
    return max(0, min(100, int(value)))


def next_match(row_texts: list[tuple[str, ...]], query: str, start: int, forward: bool) -> int:
    """查找下一个匹配行索引（纯函数，便于离线单测；与翻译历史同口径）。

    部分文字匹配：任一数据列归一化后**包含**查询词即命中（不区分大小写，
    时长、语音文本与译文三列参与，播放按钮列除外）；从 ``start`` 行起沿
    ``forward`` 方向循环扫描（next 从下一行、prev 从上一行开始）；
    ``start`` 为 -1（无当前行）时 next 从第 0 行、prev 从最后一行开始；
    找不到或查询词为空返回 -1。
    """
    count = len(row_texts)
    needle = normalize(query)
    if count == 0 or not needle:
        return -1
    base = start if start >= 0 else (-1 if forward else count)
    for offset in range(1, count + 1):
        index = (base + (offset if forward else -offset)) % count
        if any(needle in normalize(cell) for cell in row_texts[index]):
            return index
    return -1


def duration_cell_text(duration: int, playing_row: int | None, row: int, remaining: int) -> str:
    """第二列显示文本（纯函数）：播放行显示剩余倒计时，其余显示音频时长。"""
    if playing_row is not None and row == playing_row:
        return format_duration(remaining)
    return format_duration(duration)


def _index_after_delete(deleted_index: int, new_count: int) -> int:
    """计算删除后应回位选中的新行索引（纯函数，与识曲历史同一公式）。

    优先保持原位置（被删行的下一行顺位前移到该处）；若原索引在新列表中
    越界（删的是末尾行）则回退到前一行；删除后已无任何记录返回 -1。
    """
    if new_count <= 0:
        return -1
    return min(deleted_index, new_count - 1)


# ---- 音频导出（纯函数，离线可测；写入与重名判断均不依赖 GUI） ------------------------

#: 导出目录名（与 asr.db 同级：renpy_overlay_cache\asr）
EXPORT_DIR_NAME = "asr"
#: 全部导出的分片大小（每轮事件循环处理的记录数，避免大库冻结 UI）
EXPORT_BATCH_SIZE = 8
#: 单条导出结果状态（:func:`export_audio_bytes` 的返回值）
EXPORT_EXPORTED = "exported"  # 成功写入
EXPORT_SKIPPED = "skipped"  # 重名或 BLOB 为空：跳过不覆盖
EXPORT_FAILED = "failed"  # 目录创建或写入失败


def export_target_dir(db_path: Path) -> Path:
    """导出目录：asr.db 同级的 ``renpy_overlay_cache/asr``（纯函数）。"""
    return Path(db_path).parent / EXPORT_DIR_NAME


def blob_extension(blob: bytes) -> str:
    """按 BLOB 魔数推断扩展名（本库音频为 16k 单声道 wav → .wav）。

    当前落库链路只产生 wav（RIFF....WAVE）；额外识别 Ogg/MP3 魔数以便
    旧库或手工导入数据导出时命名正确，未知格式按 wav 兜底。写入字节
    始终是数据库原始 BLOB，不转码。
    """
    if len(blob) >= 12 and blob[:4] == b"RIFF" and blob[8:12] == b"WAVE":
        return ".wav"
    if blob.startswith(b"OggS"):
        return ".ogg"
    if blob.startswith(b"ID3") or (len(blob) >= 2 and blob[0] == 0xFF and blob[1] & 0xE0 == 0xE0):
        return ".mp3"
    return ".wav"


def export_audio_bytes(blob: bytes, target_dir: Path, record_id: int) -> str:
    """把数据库音频原始 BLOB 写入 ``target_dir/<asr_id>.wav``（纯 IO，前台静默）。

    文件名以记录主键的十进制字符串命名（无前导零）；写入用 ``xb`` 独占
    创建语义，从机制上保证绝不覆盖/截断既有文件（同名目录经 exists 预检
    跳过）。重名或 BLOB 为空返回跳过、目录创建或写盘失败返回失败，均只记
    日志不抛出，调用方继续处理其余记录。
    """
    if not blob:
        logger.warning("导出跳过（asr_id=%s）：音频 BLOB 为空", record_id)
        return EXPORT_SKIPPED
    target = target_dir / f"{record_id}{blob_extension(blob)}"
    if target.exists():  # 文件或目录同名均跳过（预检 + "xb" 独占创建双保险）
        logger.info("导出跳过（asr_id=%s）：目标已存在（%s）", record_id, target)
        return EXPORT_SKIPPED
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:  # 含父路径被文件占位的 FileExistsError：目录创建失败
        logger.warning("导出失败（asr_id=%s）：目录创建失败（%s）：%s", record_id, target_dir, exc)
        return EXPORT_FAILED
    try:
        with open(target, "xb") as handle:  # 独占创建：文件不存在才创建
            handle.write(blob)
    except FileExistsError:  # exists 预检与写入之间的竞态窗口兜底
        logger.info("导出跳过（asr_id=%s）：目标已存在（%s）", record_id, target)
        return EXPORT_SKIPPED
    except OSError as exc:
        logger.warning("导出失败（asr_id=%s → %s）：%s", record_id, target, exc)
        return EXPORT_FAILED
    logger.debug("已导出（asr_id=%s）→ %s（%d 字节原始 BLOB）", record_id, target, len(blob))
    return EXPORT_EXPORTED


class _AsrTableModel(QAbstractTableModel):
    """语音识别记录四列表格模型：行 = ``(asr_id, duration, text, translation)``。

    第一列不放数据（播放按钮经 setIndexWidget 由窗口管理）；第二列播放行
    显示倒计时（窗口每秒经 :meth:`set_remaining` 刷新）；第三列语音文本；
    第四列译文。
    """

    def __init__(self, store: AsrStore | None) -> None:
        super().__init__()
        self._store = store
        #: 行缓存与 AsrStore.entries() 同构：(asr_id, duration, text, translation)
        self._rows: list[tuple[int, int, str, str]] = []
        self._playing_row: int | None = None
        self._remaining = 0
        self._query = ""  # 归一化后的查找词（"" = 无高亮）

    # ---- Qt 标准模型接口 ---------------------------------------------------

    def rowCount(self, parent: QModelIndex = _NO_PARENT) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = _NO_PARENT) -> int:  # noqa: N802
        return len(HEADERS)

    def headerData(self, section: int, orientation, role=int):  # noqa: N802
        if (
            orientation == Qt.Orientation.Horizontal
            and role == Qt.ItemDataRole.DisplayRole
            and 0 <= section < len(HEADERS)
        ):
            return HEADERS[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self._rows):
            return None
        asr_id, duration, text, translation = self._rows[index.row()]
        if role == Qt.ItemDataRole.BackgroundRole:
            if not self._query:
                return None
            # 部分文字匹配（任一数据列包含查询词）：注意 in 对生成器是相等
            # 成员测试（识曲历史的整格精确匹配语义），部分匹配必须 any(子串)
            if any(
                self._query in normalize(cell)
                for cell in (format_duration(duration), text, translation)
            ):
                return MATCH_COLOR
            return None
        if role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            return None
        if index.column() == 1:
            return duration_cell_text(duration, self._playing_row, index.row(), self._remaining)
        if index.column() == TEXT_COLUMN:
            return text
        if index.column() == TRANSLATION_COLUMN:
            return translation
        return None  # 第一列由按钮 widget 呈现

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:  # noqa: N802
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    # ---- 数据供给与播放状态 -------------------------------------------------

    def set_records(self, records: list[tuple[int, int, str, str]]) -> None:
        """整体重建行缓存（打开窗口 refresh / 删除后调用）。"""
        self.beginResetModel()
        self._rows = list(records)
        self.endResetModel()

    def set_playing_row(self, row: int | None) -> None:
        """更新播放状态行（None = 全部停止）：刷新按钮文案与倒计时显示。"""
        old = self._playing_row
        self._playing_row = row
        rows = {r for r in (old, row) if r is not None and 0 <= r < len(self._rows)}
        for r in rows:
            self.dataChanged.emit(self.index(r, 0), self.index(r, len(HEADERS) - 1))

    def set_remaining(self, remaining: int) -> None:
        """更新播放行剩余秒数并仅刷新该行（倒计时每秒 tick）。"""
        self._remaining = max(0, int(remaining))
        row = self._playing_row
        if row is not None and 0 <= row < len(self._rows):
            self.dataChanged.emit(self.index(row, 1), self.index(row, 1))

    def set_query(self, query: str) -> None:
        """更新查找词并刷新整表高亮（BackgroundRole，参考翻译历史窗口）。"""
        normalized = normalize(query)
        if normalized == self._query:
            return
        self._query = normalized
        if self._rows:
            top_left = self.index(0, 0)
            bottom_right = self.index(len(self._rows) - 1, len(HEADERS) - 1)
            self.dataChanged.emit(top_left, bottom_right, [Qt.ItemDataRole.BackgroundRole])

    def row_texts(self) -> list[tuple[str, str, str]]:
        """全部行的数据列展示文本（时长/语音文本/译文，供查找纯函数消费）。"""
        return [(format_duration(row[1]), row[2], row[3]) for row in self._rows]

    @property
    def playing_row(self) -> int | None:
        return self._playing_row

    def row_id_at(self, row: int) -> int | None:
        """第 ``row`` 行的 asr_id；越界返回 None。"""
        if 0 <= row < len(self._rows):
            return self._rows[row][0]
        return None

    def duration_at(self, row: int) -> int:
        """第 ``row`` 行的音频时长（秒）；越界返回 0。"""
        if 0 <= row < len(self._rows):
            return self._rows[row][1]
        return 0

    def text_at(self, row: int) -> str:
        """第 ``row`` 行的语音文本（Ctrl+C 复制原文用）；越界返回空串。"""
        if 0 <= row < len(self._rows):
            return self._rows[row][2]
        return ""

    def translation_at(self, row: int) -> str:
        """第 ``row`` 行的译文；越界返回空串。"""
        if 0 <= row < len(self._rows):
            return self._rows[row][3]
        return ""


class _TextCopyTableView(QTableView):
    """Ctrl+C 同时复制选中行原文与译文的表格视图（不复制时长/音频）。"""

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_C and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self._copy_text_selection()
            event.accept()
            return
        super().keyPressEvent(event)

    def _copy_text_selection(self) -> None:
        model = self.model()
        selection = self.selectionModel()
        if model is None or selection is None:
            return
        rows = sorted({index.row() for index in selection.selectedIndexes()})
        lines: list[str] = []
        for row in rows:
            line = copy_line(
                model.data(model.index(row, TEXT_COLUMN)),
                model.data(model.index(row, TRANSLATION_COLUMN)),
            )
            if line:
                lines.append(line)
        if lines:
            QApplication.clipboard().setText("\n".join(lines))
            logger.debug("已复制语音识别原文+译文（%d 条）", len(lines))


class _VolumeSlider(QSlider):
    """音量控制条：鼠标拖拽与滚轮线性调节，不响应键盘。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setRange(0, 100)
        self.setValue(0)  # 初始静音（每次打开重置由 showEvent 负责）
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def wheelEvent(self, event) -> None:  # noqa: N802
        delta = event.angleDelta().y()
        if delta != 0:
            self.setValue(volume_from_wheel(delta, self.value()))
        event.accept()


class _QtPlayerAdapter:
    """QMediaPlayer 封装：播放内存 wav 字节（真实实现；离线测试注入 stub）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer

        self._player = QMediaPlayer(parent)
        self._audio = QAudioOutput(parent)
        self._player.setAudioOutput(self._audio)
        self._buffer = QBuffer(parent)
        #: 播放自然结束（EndOfMedia）回调（由窗口注入，倒计时复位用）
        self.on_finished = None
        self._player.mediaStatusChanged.connect(self._on_status)

    def _on_status(self, status) -> None:
        from PyQt6.QtMultimedia import QMediaPlayer

        if status == QMediaPlayer.MediaStatus.EndOfMedia and self.on_finished:
            self.on_finished()

    def play_bytes(self, blob: bytes) -> None:
        self._buffer.close()
        self._buffer.setData(QByteArray(blob))
        self._buffer.open(QBuffer.OpenModeFlag.ReadOnly)
        self._player.setSourceDevice(self._buffer)
        self._player.play()

    def stop(self) -> None:
        self._player.stop()

    def set_volume(self, value: int) -> None:
        """设置播放音量（0-100，与音量控制条刻度一致）：所有条目共用。"""
        self._audio.setVolume(clamp_volume(value) / 100.0)


class AsrHistoryWindow(QWidget):
    """语音识别历史窗口（单例复用：close = hide，refresh 重建数据）。"""

    def __init__(self, store: AsrStore | None, player=None) -> None:
        super().__init__()
        self._store = store
        self.setWindowTitle("语音识别历史")
        self.resize(920, 560)
        self.setPalette(self._dark_palette())
        self.setAutoFillBackground(True)

        #: 播放适配器（鸭子接口 play_bytes/stop；离线测试注入 stub）
        self._player = player if player is not None else _QtPlayerAdapter(self)
        self._player.on_finished = self._finish_playback
        self._playing_row = -1  # 当前播放行（-1 = 无）
        self._remaining = 0

        # 上部：查找行（参考翻译历史窗口：部分文字匹配、不区分大小写）
        self._search_edit = QLineEdit()
        self._prev_btn = QPushButton("上一个")
        self._next_btn = QPushButton("下一个")
        self._delete_btn = QPushButton("删除")
        self._delete_btn.setEnabled(False)  # 无选中行时不可用
        self._export_btn = QPushButton("导出")
        self._export_btn.setEnabled(False)  # 无选中记录时不可用（与删除同规则）
        self._export_all_btn = QPushButton("全部导出")
        self._export_all_btn.setEnabled(False)  # 空库时不可用（refresh 同步）
        self._search_edit.returnPressed.connect(lambda: self._find(forward=True))
        self._prev_btn.clicked.connect(lambda: self._find(forward=False))
        self._next_btn.clicked.connect(lambda: self._find(forward=True))
        self._delete_btn.clicked.connect(self._delete_selected)
        self._export_btn.clicked.connect(self._export_selected)
        self._export_all_btn.clicked.connect(self._export_all)
        top_row = QHBoxLayout()
        top_row.addWidget(QLabel("查找"))
        top_row.addWidget(self._search_edit, stretch=1)
        top_row.addWidget(self._prev_btn)
        top_row.addWidget(self._next_btn)
        top_row.addWidget(self._delete_btn)
        top_row.addWidget(self._export_btn)
        top_row.addWidget(self._export_all_btn)

        # 下部：四列表格（整行选择：删除/复制/导出都以行为单位）
        self._model = _AsrTableModel(store)
        self._table = _TextCopyTableView()
        self._table.setModel(self._model)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self._table.verticalHeader().setVisible(False)
        self._table.selectionModel().selectionChanged.connect(self._on_selection_changed)

        layout = QVBoxLayout(self)
        layout.addLayout(top_row)
        # 音量控制条（查找行与表格之间）：鼠标拖拽/滚轮调节，所有播放条目
        # 共用同一音量（设在播放适配器的 QAudioOutput 上，切换条目不重置）；
        # 每次打开（含隐藏后再显示）重置为静音 0（showEvent → _reset_volume）
        self._volume_slider = _VolumeSlider()
        self._volume_slider.valueChanged.connect(self._on_volume_changed)
        self._reset_volume()  # 初始静音显式同步适配器（QAudioOutput 默认为最大音量）
        layout.addWidget(self._volume_slider)
        layout.addWidget(self._table, stretch=1)

        #: 倒计时定时器：播放中每秒刷新剩余时长
        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(1000)
        self._countdown_timer.timeout.connect(self._on_countdown_tick)
        #: 行播放按钮（row → QPushButton；refresh 时重建）
        self._buttons: dict[int, QPushButton] = {}
        # 全部导出分片状态：待处理 id 队列 + [成功, 跳过, 失败] 计数
        self._export_ids: list[int] = []
        self._export_stats = [0, 0, 0]
        self._export_timer = QTimer(self)
        self._export_timer.setSingleShot(True)
        self._export_timer.setInterval(0)  # 每轮让出事件循环，大库导出 UI 不冻结
        self._export_timer.timeout.connect(self._export_all_step)

    @staticmethod
    def _dark_palette() -> QPalette:
        """暗色调色板（与识曲历史窗口同一色彩方案）。"""
        palette = QPalette()
        palette.setColor(QPalette.ColorRole.Window, QColor(24, 24, 24))
        palette.setColor(QPalette.ColorRole.WindowText, QColor(200, 200, 200))
        palette.setColor(QPalette.ColorRole.Base, QColor(18, 18, 18))
        palette.setColor(QPalette.ColorRole.AlternateBase, QColor(30, 30, 30))
        palette.setColor(QPalette.ColorRole.Text, QColor(200, 200, 200))
        palette.setColor(QPalette.ColorRole.Button, QColor(40, 40, 40))
        palette.setColor(QPalette.ColorRole.ButtonText, QColor(200, 200, 200))
        palette.setColor(QPalette.ColorRole.Highlight, QColor(45, 70, 110))
        palette.setColor(QPalette.ColorRole.HighlightedText, QColor(230, 230, 230))
        return palette

    # ---- 对外接口 -----------------------------------------------------------

    def refresh(self) -> None:
        """从数据库重建表格内容（每次打开/删除/新识别入库后调用）。"""
        playing_id = self._model.row_id_at(self._playing_row) if self._playing_row >= 0 else None
        self._stop_playback()
        records = self._store.entries() if self._store is not None else []
        self._model.set_records(records)
        self._delete_btn.setEnabled(False)  # 重建后无选中行
        self._export_btn.setEnabled(False)  # 与删除同规则：无选中不可用
        self._export_all_btn.setEnabled(
            bool(records) and not self._export_ids
        )  # 空库不可用；全部导出进行中保持禁用（防重入）
        self._rebuild_play_buttons()
        self._model.set_query(self._search_edit.text())  # 重建后保留查找高亮
        if playing_id is not None and self._playing_row == -1:
            logger.debug("刷新丢弃播放状态（asr_id=%s 已不在列表）", playing_id)
        if not records:
            logger.info(
                "语音识别历史为空（数据库 %s）",
                self._store.path if self._store is not None else "<无>",
            )

    # ---- 查找 ---------------------------------------------------------------

    def _find(self, forward: bool) -> None:
        """上一个/下一个：循环跳转到匹配行并整行高亮（部分匹配、不区分大小写）。"""
        query = self._search_edit.text()
        index = next_match(
            self._model.row_texts(), query, self._table.currentIndex().row(), forward
        )
        self._model.set_query(query)
        if index == -1:
            logger.info("语音识别历史查找无匹配（query=%r）", query)
            return
        self._select_row(index)

    # ---- 音量（所有播放条目共用，主线程操作） -----------------------------------

    def _on_volume_changed(self, value: int) -> None:
        """音量滑块 → 播放适配器：所有条目共用同一音量（切换条目不重置）。"""
        self._player.set_volume(value)

    def _reset_volume(self) -> None:
        """每次打开（含隐藏后再显示）音量重置为静音 0（需求）。

        显式同步适配器（不走 valueChanged 信号）：Qt 信号仅在数值变化时
        触发，滑块已为 0 时重复 setValue(0) 不会发出信号——不同步则适配器
        保持 QAudioOutput 默认最大音量，出现「滑块显示静音、实际播放最大」
        的脱节（实测 logs/renpy_overlay_20261011_211608.log）。
        """
        self._volume_slider.blockSignals(True)
        self._volume_slider.setValue(0)
        self._volume_slider.blockSignals(False)
        self._player.set_volume(0)

    def showEvent(self, event) -> None:  # noqa: N802
        # 单例复用（关闭 = 隐藏）：showEvent 在首次与隐藏后再显示时都会触发
        self._reset_volume()
        super().showEvent(event)

    # ---- 播放（单条互斥：切播放先停前一条） ---------------------------------------

    def _rebuild_play_buttons(self) -> None:
        """为每一行第一列放置播放按钮（setIndexWidget；文案随播放状态切换）。"""
        for button in self._buttons.values():
            button.deleteLater()
        self._buttons.clear()
        for row in range(self._model.rowCount()):
            button = QPushButton(PLAY_TEXT)
            button.clicked.connect(lambda _=False, r=row: self._toggle_play(r))
            self._table.setIndexWidget(self._model.index(row, 0), button)
            self._buttons[row] = button

    def _toggle_play(self, row: int) -> None:
        if not 0 <= row < self._model.rowCount():
            return
        if row == self._playing_row:
            self._stop_playback()  # 再点当前行：停止并恢复时长显示
            return
        asr_id = self._model.row_id_at(row)
        blob = (
            self._store.audio(asr_id) if (self._store is not None and asr_id is not None) else None
        )
        if not blob:
            logger.warning("读取音频失败（asr_id=%s），忽略播放请求", asr_id)
            return
        if self._playing_row >= 0:
            self._stop_playback()  # 单播放互斥：先停止前一条（需求）
        self._player.play_bytes(blob)
        self._playing_row = row
        self._remaining = self._model.duration_at(row)
        self._model.set_playing_row(row)
        self._model.set_remaining(self._remaining)
        self._update_button_texts()
        self._countdown_timer.start()
        logger.info("开始播放语音识别音频（asr_id=%s，%ds）", asr_id, self._remaining)

    def _stop_playback(self) -> None:
        """停止播放并恢复该行时长显示（按钮文案复位）。"""
        if self._playing_row < 0:
            return
        self._player.stop()
        self._finish_playback()

    def _finish_playback(self) -> None:
        """播放结束（手动停止或自然播完）：复位倒计时与按钮文案。"""
        self._countdown_timer.stop()
        row, self._playing_row = self._playing_row, -1
        self._model.set_playing_row(None)
        self._update_button_texts()
        if row >= 0:
            logger.debug("播放结束（row=%d），已恢复时长显示", row)

    def _on_countdown_tick(self) -> None:
        """倒计时（需求：开始播放后倒计时显示剩余时长，结束恢复时长）。"""
        self._remaining -= 1
        if self._remaining <= 0:
            self._finish_playback()
            return
        self._model.set_remaining(self._remaining)

    def _update_button_texts(self) -> None:
        for row, button in self._buttons.items():
            button.setText(STOP_TEXT if row == self._playing_row else PLAY_TEXT)

    # ---- 选择与删除 -----------------------------------------------------------

    def _on_selection_changed(self, *_args) -> None:
        has_selection = self._table.currentIndex().row() >= 0
        self._delete_btn.setEnabled(has_selection)
        self._export_btn.setEnabled(has_selection and not self._export_ids)

    def _select_row(self, row: int) -> None:
        """选中整行并滚动到可视区中央（删除回位共用）。"""
        self._table.selectRow(row)
        self._table.scrollTo(
            self._model.index(row, 0),
            QAbstractItemView.ScrollHint.PositionAtCenter,
        )

    def _delete_selected(self) -> None:
        """删除当前选中行并同步删除数据库记录，随后重建表格并原位回选。"""
        row = self._table.currentIndex().row()
        if row < 0:
            logger.info("没有选中的语音识别记录，忽略删除请求")
            return
        asr_id = self._model.row_id_at(row)
        if asr_id is None:
            return
        if row == self._playing_row:
            self._stop_playback()  # 删除正在播放的行先停止
        if self._store is None or not self._store.delete(asr_id):
            logger.warning("删除语音识别记录失败（asr_id=%s）", asr_id)
            return
        logger.info("已删除语音识别记录 asr_id=%s", asr_id)
        self.refresh()
        new_index = _index_after_delete(row, self._model.rowCount())
        if new_index != -1:
            self._select_row(new_index)

    # ---- 音频导出（不触碰选中/播放/查找高亮，前台静默） -------------------------------

    def _selected_record_id(self) -> int | None:
        """当前选中的 asr_id；无选中返回 None。"""
        return self._model.row_id_at(self._table.currentIndex().row())

    def _export_selected(self) -> None:
        """导出当前选中记录的音频（主线程同步：一次读 BLOB + 一次写盘）。"""
        asr_id = self._selected_record_id()
        if asr_id is None:
            logger.info("没有选中的语音识别记录，忽略导出请求")
            return
        if self._store is None:
            logger.warning("语音识别数据库不可用，无法导出（asr_id=%s）", asr_id)
            return
        blob = self._store.audio(asr_id)
        if blob is None:
            logger.warning("导出失败：读取音频失败（asr_id=%s）", asr_id)
            return
        result = export_audio_bytes(blob, export_target_dir(self._store.path), asr_id)
        if result == EXPORT_EXPORTED:
            logger.info("已导出语音识别音频（asr_id=%s）", asr_id)

    def _export_all(self) -> None:
        """全部导出（主线程分片）：导出全部记录，不受选中/查找/可视范围影响。

        导出目录创建失败立即中止；进行中禁用按钮防重入；单条失败/跳过
        不中断后续记录（前台静默，汇总见完成日志）。
        """
        if self._store is None or self._model.rowCount() == 0:
            logger.info("语音识别数据库不可用或暂无记录，忽略全部导出请求")
            return
        if self._export_ids:
            logger.info("全部导出已在进行中，忽略重复请求")
            return
        target_dir = export_target_dir(self._store.path)
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.warning("全部导出中止：导出目录创建失败（%s）：%s", target_dir, exc)
            return
        self._export_ids = [
            asr_id
            for row in range(self._model.rowCount())
            if (asr_id := self._model.row_id_at(row))
        ]
        self._export_stats = [0, 0, 0]
        self._export_btn.setEnabled(False)
        self._export_all_btn.setEnabled(False)
        logger.info("开始全部导出（共 %d 条）→ %s", len(self._export_ids), target_dir)
        self._export_timer.start()

    def _export_all_step(self) -> None:
        """全部导出分片步进（主线程）：每轮处理一批后让出事件循环保持 UI 响应。

        SQLite 连接全程只在主线程读取（线程约定）；导出中条目被删除时
        ``audio()`` 返回 None，按失败计数跳过，不影响其余记录。
        """
        for _ in range(EXPORT_BATCH_SIZE):
            if not self._export_ids:
                exported, skipped, failed = self._export_stats
                logger.info("全部导出完成：成功 %d / 跳过 %d / 失败 %d", exported, skipped, failed)
                self._export_ids = []
                self._export_all_btn.setEnabled(self._model.rowCount() > 0)  # 完成后恢复
                self._export_btn.setEnabled(self._selected_record_id() is not None)
                return
            asr_id = self._export_ids.pop(0)
            blob = self._store.audio(asr_id) if self._store is not None else None
            if blob is None:
                logger.warning("全部导出：读取音频失败（asr_id=%s），计入失败", asr_id)
                self._export_stats[2] += 1
                continue
            result = export_audio_bytes(blob, export_target_dir(self._store.path), asr_id)
            if result == EXPORT_EXPORTED:
                self._export_stats[0] += 1
            elif result == EXPORT_SKIPPED:
                self._export_stats[1] += 1
            else:
                self._export_stats[2] += 1
        self._export_timer.start()

    # ---- 生命周期 -----------------------------------------------------------

    def closeEvent(self, event) -> None:  # noqa: N802
        event.ignore()
        self.hide()  # 单例复用：关闭 = 隐藏，宿主退出时统一销毁
