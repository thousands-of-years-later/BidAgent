from __future__ import annotations

from enum import StrEnum

from pydantic import AliasChoices, BaseModel, ConfigDict, Field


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


class TableLayoutKind(StrEnum):
    """表格文字网格能否完整表达原始单元格的对应关系。"""

    SIMPLE = "SIMPLE"
    COMPLEX = "COMPLEX"


class DocumentPaginationKind(StrEnum):
    """文档位置是否可以可靠映射到实际渲染物理页。"""

    PHYSICAL = "PHYSICAL"
    STRUCTURAL = "STRUCTURAL"


class DocumentSourceLocatorKind(StrEnum):
    """内容块在原始解析产物中的定位方式。"""

    JSON_POINTER = "JSON_POINTER"
    OOXML_PATH = "OOXML_PATH"


class DocumentBlockSource(BaseModel):
    """内容块在原始解析产物中的确定性位置。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    artifact: str
    locator_kind: DocumentSourceLocatorKind = DocumentSourceLocatorKind.JSON_POINTER
    source_pointer: str = Field(
        validation_alias=AliasChoices("source_pointer", "json_pointer"),
    )
    mineru_page_idx: int | None = None
    bookmark_names: tuple[str, ...] = ()

    @property
    def json_pointer(self) -> str:
        """兼容仍读取 DocumentIR v1 JSON Pointer 字段的调用方。"""
        return self.source_pointer


class DocumentBlock(BaseModel):
    """按阅读顺序排列且可回溯到解析原文的最小内容块。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    type: DocumentBlockType
    text: str
    level: int | None = None
    bbox: tuple[float, float, float, float] | None = None
    target_bookmark: str | None = None
    # 旧版 DocumentIR 没有该字段；None 表示尚未检查原始表格结构。
    table_layout: TableLayoutKind | None = None
    source: DocumentBlockSource


class DocumentPage(BaseModel):
    """按文档顺序组织内容块的单元；仅 PDF 单元具备物理页码。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    document_order: int = 1
    physical_page_number: int | None = None
    printed_page_label: str | None = None
    blocks: tuple[DocumentBlock, ...]


class DocumentIR(BaseModel):
    """业务层唯一使用的、与具体解析器输出版本隔离的文档结构。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: str
    document_id: str
    parser_name: str
    parser_version: str
    parser_backend: str
    pagination_kind: DocumentPaginationKind = DocumentPaginationKind.PHYSICAL
    pages: tuple[DocumentPage, ...]

    @property
    def page_count(self) -> int | None:
        """仅在具有可靠渲染分页时返回物理页数。"""
        if self.pagination_kind is not DocumentPaginationKind.PHYSICAL:
            return None
        return len(self.pages)
