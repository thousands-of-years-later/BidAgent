from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class DocxPageLine:
    """DOCX 正文中带分页、字符位置和 OOXML 定位的一行可见文字。"""

    physical_page_number: int
    text: str
    source_pointer: str
    character_start_offset: int
    character_end_offset: int

    def __post_init__(self) -> None:
        if self.physical_page_number < 1:
            raise ValueError("physical_page_number must be positive")
        if not self.text.strip():
            raise ValueError("DOCX page line text must not be blank")
        if not self.source_pointer.strip():
            raise ValueError("DOCX page line source pointer must not be blank")
        if self.character_start_offset < 0:
            raise ValueError("character_start_offset must not be negative")
        if self.character_end_offset <= self.character_start_offset:
            raise ValueError(
                "character_end_offset must be greater than character_start_offset"
            )
        if (
            self.character_end_offset - self.character_start_offset
            != len(self.text)
        ):
            raise ValueError("DOCX page line character offsets must match text length")


@dataclass(frozen=True, slots=True)
class DocxPaginationEvidence:
    """本地 OOXML 有序正文行、字符位置及分页完整性诊断结果。"""

    lines: tuple[DocxPageLine, ...]
    pagination_reliable: bool

    def __post_init__(self) -> None:
        previous_end_offset = 0
        for line in self.lines:
            if line.character_start_offset < previous_end_offset:
                raise ValueError("DOCX page line character offsets must not overlap")
            previous_end_offset = line.character_end_offset
