from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class DocumentBlockType(StrEnum):
    """统一文档结构支持的内容块类型。"""

    TITLE = "TITLE"
    TEXT = "TEXT"
    INDEX = "INDEX"
    TABLE = "TABLE"
    LIST = "LIST"
    PAGE_NUMBER = "PAGE_NUMBER"
    IMAGE = "IMAGE"
    EQUATION = "EQUATION"
    OTHER = "OTHER"


class DocumentBlockSource(BaseModel):
    """内容块在 MinerU 原始 JSON 中的确定性位置。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    artifact: str
    json_pointer: str
    mineru_page_idx: int


class DocumentBlock(BaseModel):
    """按阅读顺序排列且可回溯到解析原文的最小内容块。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    type: DocumentBlockType
    text: str
    level: int | None = None
    bbox: tuple[float, float, float, float] | None = None
    source: DocumentBlockSource


class DocumentPage(BaseModel):
    """PDF 物理页及其印刷页码、内容块。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    physical_page_number: int
    printed_page_label: str | None = None
    blocks: tuple[DocumentBlock, ...]


class DocumentIR(BaseModel):
    """业务层唯一使用的、与 MinerU 输出版本隔离的文档结构。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: str
    document_id: str
    parser_name: str
    parser_version: str
    parser_backend: str
    pages: tuple[DocumentPage, ...]

    @property
    def page_count(self) -> int:
        """返回 PDF 的物理页数。"""
        return len(self.pages)
