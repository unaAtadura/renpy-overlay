"""实时语音识别显示文本与流式替换的纯计算。

全部为纯函数，便于离线测试（见 ``tests/test_stream_window.py``）：
``compose_live_text`` 组合实时识别全文，``plan_stream_replace`` 差分
计算流式替换计划（供 ``BodyWindow.replace_stream`` 使用）；
``flatten_region_text`` / ``plan_batch_tokens`` 服务多瞄准器汇总上屏的
区域文本压平与排版 token 计划（供 ``BodyWindow.feed_segments`` 使用）。
"""

from __future__ import annotations

from collections.abc import Sequence

#: 批量排版 token：单字符为 ``str``；行首色块为 ``("block", color)`` 元组
#: （color 为截图区域窗口的边框色 QColor，渲染层直接作画刷使用）。
#: 换行仍用既有 ``"\n"`` 字符 token，不引入第三种类型。
BlockToken = tuple[str, object]

#: 句末符号（实时语音识别：结尾为这些符号时主动换行；中英文句号/问号/感叹号）
SENTENCE_END_PUNCTUATION = "。．.？！?!"


def has_sentence_end(text: str) -> bool:
    """文本是否以句末符号结尾（纯函数，离线测试用）。"""
    return bool(text) and text[-1] in SENTENCE_END_PUNCTUATION


def strip_asr_line_breaks(text: str) -> str:
    """删除语音识别返回文本中的换行符（纯函数，离线测试用）。

    需求：句末符号后已带换行符的，删除该换行符（换行由工具侧主动控制，
    防止与主动换行叠加出双换行）；非句末处的换行符一并删除（已确认决议），
    保证「整段连续文字」观感。
    """
    return text.replace("\r", "").replace("\n", "")


def compose_live_text(finals: list[str], current: str) -> str:
    """组合实时语音识别的显示全文（纯函数，离线测试用）。

    已定稿句逐句换行；当前句原样展示、以句末符号结尾时主动补换行
    （需求：结尾为中英文句号/问号/感叹号等句末符号时主动换行）。输入句
    先经 :func:`strip_asr_line_breaks` 归一化。
    """
    parts = [s + "\n" for s in map(strip_asr_line_breaks, finals) if s]
    cleaned = strip_asr_line_breaks(current)
    if cleaned:
        parts.append(cleaned)
        if has_sentence_end(cleaned):
            parts.append("\n")
    return "".join(parts)


def plan_stream_replace(old_text: str, typed_count: int, new_text: str) -> tuple[int, str]:
    """计算正文流式替换计划（纯函数，离线测试用）。

    返回 ``(撤销的已打字数, 新待显示文本)``：new 与 old 的公共前缀保留
    已排版字形；前缀之后旧内容全部撤销（已打字部分计入撤销数，未打字
    部分直接丢弃），待显示文本从撤销点起重喂。纯追加时撤销 0 字。
    """
    if new_text.startswith(old_text):
        return 0, new_text[typed_count:]
    limit = min(len(old_text), len(new_text))
    common = 0
    while common < limit and old_text[common] == new_text[common]:
        common += 1
    untype = max(0, typed_count - common)
    return untype, new_text[typed_count - untype :]


# ---- 多瞄准器汇总上屏：区域文本压平与批量 token 计划 --------------------------


def flatten_region_text(text: str) -> str:
    """区域译文压平（纯函数）：首尾 strip + 内部换行各压平为单个空格。

    多区域汇总上屏要求「不同区域各占新行」：区域内嵌换行会破坏该约定，
    显示层压平为空格（自然折行仍由正文窗按可用宽度进行）；落盘与缓存
    仍存原始文本（仅显示层转换，不影响 screenshot.db 与签名缓存内容）。
    """
    return text.replace("\r\n", " ").replace("\r", " ").replace("\n", " ").strip()


def plan_batch_tokens(segments: Sequence[tuple[object, str]]) -> list[str | BlockToken]:
    """多区域汇总段落的排版 token 计划（纯函数，离线测试用）。

    ``segments`` 为 ``[(色块颜色, 区域文本), ...]``（按截图区域窗口创建
    序）；每个区域展开为 ``[("block", color), 字符...]``。块 token 上屏
    时若当前行非空自动换行（区域各占新行，无需显式 nl token）；区域
    文本经 :func:`flatten_region_text` 压平，段内不再产生换行。
    """
    tokens: list[str | BlockToken] = []
    for color, text in segments:
        tokens.append(("block", color))
        tokens.extend(flatten_region_text(text))
    return tokens
