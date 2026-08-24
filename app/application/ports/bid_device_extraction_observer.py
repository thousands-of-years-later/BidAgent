from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from app.business.bid_parsing.tender_device_library import (
    TenderSectionBoundarySourceKind,
)
from app.domain.bid_device_library import BidDeviceExtractionPath


class BidDeviceExtractionStage(StrEnum):
    """允许展示给诊断控制台的受限编排阶段，不携带正文和 LLM 响应。"""

    SECTION_BODY_LOCATED = "SECTION_BODY_LOCATED"
    SECTION_BOUNDARY_UNRESOLVED = "SECTION_BOUNDARY_UNRESOLVED"
    ANNEX_CANDIDATES_EXTRACTED = "ANNEX_CANDIDATES_EXTRACTED"
    HEADING_CANDIDATES_EXTRACTED = "HEADING_CANDIDATES_EXTRACTED"
    PATH_SELECTED = "PATH_SELECTED"


class BidDeviceExtractionBranch(StrEnum):
    """设备参数三条互斥解析分支，名称只用于受限诊断。"""

    ANNEX_TABLE = "ANNEX_TABLE"
    HEADING_SEGMENTS = "HEADING_SEGMENTS"
    TABLE_FALLBACK = "TABLE_FALLBACK"


@dataclass(frozen=True, slots=True)
class BidDeviceExtractionStageEvent:
    """阶段事件仅保留页码、数量和枚举，防止原始招标正文进入日志。"""

    stage: BidDeviceExtractionStage
    start_page_number: int | None = None
    end_page_number: int | None = None
    start_source_kind: TenderSectionBoundarySourceKind | None = None
    end_source_kind: TenderSectionBoundarySourceKind | None = None
    candidate_count: int | None = None
    branch: BidDeviceExtractionBranch | None = None
    extraction_path: BidDeviceExtractionPath | None = None
    table_count: int | None = None


class BidDeviceExtractionStageObserver(Protocol):
    """应用层阶段观察端口；生产默认空实现，不改变事务及提取结果。"""

    def observe(self, event: BidDeviceExtractionStageEvent) -> None: ...


class NullBidDeviceExtractionStageObserver:
    """默认无副作用观察器，避免为正常生产调用引入额外日志。"""

    def observe(self, event: BidDeviceExtractionStageEvent) -> None:
        del event
