from __future__ import annotations

from dataclasses import dataclass
from typing import BinaryIO, Protocol, runtime_checkable

from app.agents.bid_table_vision_output_schemas import VisionTableDeviceNameOutput
from app.business.bid_parsing.tender_device_library import TenderTableGroup


@dataclass(frozen=True, slots=True)
class RenderedTenderTableImage:
    """单个原始表格块的受限 PNG 裁剪及白名单元数据。"""

    source_block_id: str
    physical_page_number: int
    source_row_count: int
    png_bytes: bytes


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
