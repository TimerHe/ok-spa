"""游戏文本的归一化与清洗（构建索引用，也被知识导出复用）。"""

from __future__ import annotations

import re

# <Tag>、</>、<popuplink id="418">、<_S_Red36_B> 这类内联富文本/样式标签：标签名必须以
# ASCII 字母或下划线开头（名字里可带点号，如 <S_White22_0.3>、<Highlight22.5>；或为闭合标签 </>），
# 避免把正文里的 "a < b 且 c > d" 当成标签删掉。
_TAG_RE = re.compile(r"</>|</?[_A-Za-z][A-Za-z0-9_.]*(?:[\s=][^<>\n]{0,60})?>")


def normalize_newlines(text: str) -> str:
    """把 CRLF/CR 统一为 LF，便于比较不同导出批次的同一段文本。"""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def clean_rich_text(text: str) -> str:
    """去掉游戏富文本标签并统一换行，保留 {0} 之类的占位符。"""
    cleaned = _TAG_RE.sub("", normalize_newlines(text))
    lines = [line.rstrip() for line in cleaned.split("\n")]
    return "\n".join(lines).strip()
