from __future__ import annotations

from dataclasses import dataclass
from typing import BinaryIO, Protocol, runtime_checkable

from app.agents.bid_table_vision_output_schemas import (
    VisionTableDeviceNameOutput,
    VisionTableParameterOutput,
)
from app.business.bid_parsing.tender_device_library import (
    LocatedDocumentBlock,
    TenderTableGroup,
)
from app.domain.ori_document import DocumentFormat


class DocxTableConversionError(ValueError):
    """DOCX 临时表格 PDF 转换过程的技术失败。"""


class TableVisualRenderError(ValueError):
    """原文 PDF 或隔离表格 PDF 无法完成渲染的技术失败。"""


@dataclass(frozen=True, slots=True)
class RenderedTenderTableImage:
    """单个原始表格块的受限 PNG 裁剪及白名单元数据。"""

    source_block_id: str
    physical_page_number: int
    source_row_count: int
    png_bytes: bytes


@dataclass(frozen=True, slots=True)
class VisualTableImage:
    """视觉参数提取的原文表格图；DOCX 临时分页不冒充原文物理页。"""

    source_block_id: str
    rendered_page_number: int
    original_page_number: int | None
    png_bytes: bytes


@runtime_checkable
class TenderTableVisualImagePreparer(Protocol):
    async def prepare(
        self,
        source_stream: BinaryIO,
        located: LocatedDocumentBlock,
        file_format: DocumentFormat,
    ) -> tuple[VisualTableImage, ...]: ...


@runtime_checkable
class TenderTableImageRenderer(Protocol):
    def render(
        self,
        stream: BinaryIO,
        group: TenderTableGroup,
    ) -> tuple[RenderedTenderTableImage, ...]: ...


@runtime_checkable
class BidTableVision(Protocol):
    @property
    def model_name(self) -> str: ...

    async def identify_device_names(
        self,
        pdf_stream: BinaryIO,
        table_group: TenderTableGroup,
    ) -> VisionTableDeviceNameOutput: ...

    async def extract_parameters(
        self,
        images: tuple[VisualTableImage, ...],
        *,
        known_device_name: str | None = None,
    ) -> VisionTableParameterOutput: ...
