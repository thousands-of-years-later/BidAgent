from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class DocxPageLine:
    """DOCX 正文中带本地分页证据和 OOXML 定位的一行可见文字。"""

    physical_page_number: int
    text: str
    source_pointer: str

    def __post_init__(self) -> None:
        if self.physical_page_number < 1:
            raise ValueError("physical_page_number must be positive")
        if not self.text.strip():
            raise ValueError("DOCX page line text must not be blank")
        if not self.source_pointer.strip():
            raise ValueError("DOCX page line source pointer must not be blank")


@dataclass(frozen=True, slots=True)
class DocxPaginationEvidence:
    """本地 OOXML 分页行及其能否可靠限定前三页的判断。"""

    lines: tuple[DocxPageLine, ...]
    pagination_reliable: bool

