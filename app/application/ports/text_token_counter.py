from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class TextTokenCounter(Protocol):
    """以固定离线 tokenizer 计算最终待向量化文本的 token 数。"""

    def count(self, text: str) -> int: ...
