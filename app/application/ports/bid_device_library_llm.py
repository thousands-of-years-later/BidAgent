from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from app.agents.bid_device_library_output_schemas import (
    DeviceLineIdentificationOutput,
    SegmentFactExtractionOutput,
    TableCrossReferenceOutput,
    TableDeviceNameExtractionOutput,
    TableHeaderAssessmentOutput,
    TableDeviceCellIdentificationOutput,
)
from app.business.bid_parsing.tender_device_library import (
    TenderCandidateLine,
    TenderTableCell,
    TenderTableGrid,
)
from app.domain.bid_device_library import TenderSourceReference


class BidDeviceLLMOutputTruncatedError(ValueError):
    """模型因输出额度耗尽而截断 JSON；调用方可缩小事实批次后继续。"""


@dataclass(frozen=True, slots=True)
class BidDevicePromptSource:
    source_id: str
    text: str
    source_ref: TenderSourceReference


@runtime_checkable
class BidDeviceLibraryLLM(Protocol):
    @property
    def model_name(self) -> str: ...

    async def identify_device_lines(self, lines: tuple[TenderCandidateLine, ...]) -> DeviceLineIdentificationOutput: ...

    async def identify_device_parameter_titles(
        self,
        titles: tuple[TenderCandidateLine, ...],
    ) -> DeviceLineIdentificationOutput: ...

    async def extract_segment_facts(self, device_name: str, items: tuple[BidDevicePromptSource, ...]) -> SegmentFactExtractionOutput: ...

    async def classify_table_header(self, grid: TenderTableGrid) -> TableHeaderAssessmentOutput: ...

    async def detect_cross_reference(self, cells: tuple[TenderTableCell, ...]) -> TableCrossReferenceOutput: ...

    async def identify_table_device_names(
        self,
        grid: TenderTableGrid,
    ) -> TableDeviceNameExtractionOutput: ...

    async def identify_table_device_name_cells(
        self,
        cells: tuple[TenderTableCell, ...],
    ) -> TableDeviceCellIdentificationOutput: ...

    async def extract_table_facts(
        self,
        device_name: str,
        grid: TenderTableGrid,
    ) -> SegmentFactExtractionOutput: ...
